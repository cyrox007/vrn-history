"""A08.3: deliberately limited north-up uniform WebMercator raster overlay.

Two documented opposite calibration points fix the transform. Two disjoint
documented quadrant controls independently check it. No arbitrary warp.
"""
from datetime import datetime
from collections import namedtuple
from hashlib import sha256
from io import BytesIO
import re
from math import asinh, atan, atan2, cos, degrees, hypot, isfinite, pi, radians, sin, sinh, sqrt, tan
from PIL import Image, UnidentifiedImageError
from sqlalchemy import and_, select
from components.models import ArchivePage, HistoricalEntity, HistoricalGeographyObservation as Observation, HistoricalMapCalibration as Calibration
from services.admin_audit import stage_activity
from services.archive_pages import IMAGE_TYPES,MAX_SCAN_BYTES,MAX_SCAN_PIXELS
from services.dictionary import _actor, _locked_source
from services.geography_observations import _public_query, historical_map_page
from services.historical_access import locked_rows
from services.research_review import ReviewConflict
from services.research_locator import normalized

EARTH = 6378137.0
LIMIT_LAT = 85.05112878
MAX_OVERLAYS = 12
MAX_CROP_BYTES = MAX_SCAN_BYTES
CROP_FIELDS = ("crop_left", "crop_top", "crop_right", "crop_bottom")
Scan = namedtuple("Scan", "media_type scan_data")


class _BoundedPNG(BytesIO):
    def write(self,data):
        if self.tell()+len(data)>MAX_CROP_BYTES:
            raise ValueError("PNG фрагмента превышает 6 МиБ; выберите меньшую область.")
        return super().write(data)
ROLES = ("nw", "se", "ne", "sw")
ROLE_LABELS = {"nw":"Северо-запад (привязка)","se":"Юго-восток (привязка)",
               "ne":"Северо-восток (независимая проверка)","sw":"Юго-запад (независимая проверка)"}


def _number(raw, label, lo, hi):
    if isinstance(raw,bool):
        raise ValueError(f"{label}: укажите число.")
    try:value=float(raw)
    except (TypeError,ValueError,OverflowError):raise ValueError(f"{label}: укажите число.")
    if not isfinite(value) or not lo<=value<=hi:
        raise ValueError(f"{label}: значение вне допустимых границ.")
    return value


def _text(raw, label, limit):
    value=normalized(raw or "")
    if not 3<=len(value)<=limit:raise ValueError(f"{label}: укажите проверяемое основание (3–{limit} знаков).")
    return value


def _merc(lat,lon):
    return EARTH*radians(lon),EARTH*asinh(tan(radians(lat)))


def _wgs(x,y):
    if abs(x)>EARTH*pi or abs(y)>EARTH*pi:raise ValueError("Границы выходят за WebMercator или пересекают 180°.")
    return degrees(atan(sinh(y/EARTH))),degrees(x/EARTH)


def _distance(a,b):
    lat1,lon1=map(radians,a);lat2,lon2=map(radians,b)
    h=sin((lat2-lat1)/2)**2+cos(lat1)*cos(lat2)*sin((lon2-lon1)/2)**2
    return 2*EARTH*atan2(sqrt(min(1,h)),sqrt(max(0,1-h)))


def crop_bounds(width,height,raw):
    """All blank is the legacy full scan; otherwise exact integer half-open bounds."""
    if raw is None:return None
    if not isinstance(raw,(tuple,list)) or len(raw)!=4:raise ValueError("Укажите четыре целые границы фрагмента.")
    if all(v is None or v=="" for v in raw):return None
    if any(type(v) is not int and (not isinstance(v,str) or not re.fullmatch(r"[0-9]{1,9}",v)) for v in raw):
        raise ValueError("Укажите четыре целые границы фрагмента.")
    l,t,r,b=map(int,raw)
    if not (0<=l<r<=width and 0<=t<b<=height and r-l>=100 and b-t>=100):
        raise ValueError("Фрагмент должен быть внутри исходного растра и не меньше 100×100 пикселей.")
    return l,t,r,b


def calibration_crop(row):
    return crop_bounds(row.width,row.height,tuple(getattr(row,k) for k in CROP_FIELDS))


def _crop_png(scan,width,height,sha,rect):
    """Lossless decoded pixel crop only; strip source metadata, cap delivery bytes."""
    if not rect or len(scan)>MAX_SCAN_BYTES or sha256(scan).hexdigest()!=sha:
        raise ValueError("Исходный растр не подтверждён.")
    try:
        with Image.open(BytesIO(scan),formats=list(IMAGE_TYPES)) as image:
            if image.size!=(width,height) or width*height>MAX_SCAN_PIXELS or getattr(image,"n_frames",1)!=1 or image.getexif().get(274,1)!=1:
                raise ValueError("Неверные размеры/ориентация оригинала.")
            mode="RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
            part=image.crop(rect)
            if part.mode!=mode:part=part.convert(mode)
            part.info.clear()
        with part, _BoundedPNG() as out:
            part.save(out,format="PNG",compress_level=3)
            return out.getvalue()
    except (OSError,UnidentifiedImageError,Image.DecompressionBombError,SyntaxError) as exc:
        raise ValueError("Не удалось подготовить фрагмент точного оригинала.") from exc


def fit_calibration(width,height,controls,uncertainty,*,crop=None):
    """Pure bounded geometry; WGS84 ground residual is not historical accuracy."""
    if type(width) is not int or type(height) is not int or width<100 or height<100 or width*height>MAX_SCAN_PIXELS:
        raise ValueError("Для привязки нужен растр от 100×100 пикселей до 20 мегапикселей.")
    rect=crop_bounds(width,height,crop)
    l,t,r,b=rect or (0,0,width,height)
    fw,fh=r-l,b-t
    uncertainty=_number(uncertainty,"Заявленная погрешность, м",1,5000)
    if not isinstance(controls,list) or len(controls)!=4:
        raise ValueError("Требуются четыре разных документированных контрольных положения.")
    clean=[]
    for role,raw in zip(ROLES,controls):
        if not isinstance(raw,dict):raise ValueError("Некорректное контрольное положение.")
        label=ROLE_LABELS[role]
        x=_number(raw.get("x"),label+" X",0,width)
        y=_number(raw.get("y"),label+" Y",0,height)
        lat=_number(raw.get("lat"),label+" широта",-LIMIT_LAT,LIMIT_LAT)
        lon=_number(raw.get("lon"),label+" долгота",-180,180)
        reference=_text(raw.get("reference"),label+" основание",255)
        if rect and not (l<=x<r and t<=y<b):raise ValueError("Контрольное положение вне выбранного фрагмента.")
        if ((x-l>fw*.25) if role.endswith("w") else (x-l<fw*.75)) or ((y-t>fh*.25) if role.startswith("n") else (y-t<fh*.75)):
            raise ValueError("Контрольные положения должны находиться в крайних четвертях соответствующих углов растра.")
        clean.append(dict(x=x,y=y,lat=lat,lon=lon,reference=reference))
    a,b,c,d=clean
    ax,ay=_merc(a["lat"],a["lon"]);bx,by=_merc(b["lat"],b["lon"])
    sx=(bx-ax)/(b["x"]-a["x"]);sy=(ay-by)/(b["y"]-a["y"])
    if sx<=0 or sy<=0 or abs(sx-sy)>max(sx,sy)*.02:
        raise ValueError("Карта не соответствует северу вверх и равномерному масштабу WebMercator (расхождение более 2%).")
    scale=(sx+sy)/2
    x0=ax-scale*(a["x"]-l);y0=ay+scale*(a["y"]-t)
    north,west=_wgs(x0,y0);south,east=_wgs(x0+scale*fw,y0-scale*fh)
    if not south<north or not west<east or east-west>30 or north-south>30:
        raise ValueError("Некорректные или слишком широкие границы региональной карты.")
    dx=_distance((north,west),(north,east));dy=_distance((north,west),(south,west))
    if min(dx,dy)<10 or _distance((north,west),(south,east))>1_000_000 or uncertainty>min(dx,dy)*.1:
        raise ValueError("Предельный охват 1000 км; погрешность не более 10% короткой стороны и 5000 м.")
    residual=max(_distance(_wgs(x0+scale*(p["x"]-l),y0-scale*(p["y"]-t)),(p["lat"],p["lon"])) for p in clean)
    if residual>uncertainty:raise ValueError(f"Контрольные положения не сходятся: остаток {residual:.1f} м больше заявленной погрешности.")
    return dict(width=width,height=height,controls=clean,south=south,west=west,north=north,east=east,
                uncertainty_m=uncertainty,residual_m=residual,**dict(zip(CROP_FIELDS,rect or (None,)*4)))


def current_calibration(db,observation):
    if not observation:return None
    return db.scalar(select(Calibration).where(Calibration.observation_id==observation.id,
        Calibration.observation_version==observation.version).order_by(Calibration.version.desc()).limit(1)
        .execution_options(populate_existing=True))


def _locked_observation(db,actor_id,entity_id,observation_id,expected):
    actor=_actor(db,actor_id,admin=True)
    entity=db.get(HistoricalEntity,entity_id,with_for_update=True,populate_existing=True)
    obs=db.get(Observation,observation_id,with_for_update=True,populate_existing=True) if observation_id else None
    if not entity or not obs or obs.entity_id!=entity_id or obs.kind!="historical_map" or obs.version!=expected:
        raise ReviewConflict("Свидетельство карты изменилось. Откройте его заново.")
    return actor,obs


def _audit(db,actor,obs,row,action):
    stage_activity(db_session=db,user_id=actor.id,username=actor.username,
        action="geography.calibration_"+action,entity_type="historical_entity",entity_id=obs.entity_id,
        description="Проверенная геопривязка карты",
        changes={"observation_id":obs.id,"observation_version":obs.version,"calibration_id":row.id,
                 "version":row.version,"active":bool(row.active)})


def save_calibration(db,actor_id,entity_id,observation_id,form):
    with db.begin_nested():
        actor,obs=_locked_observation(db,actor_id,entity_id,observation_id,form.get("observation_version",type=int))
        current=current_calibration(db,obs)
        if form.get("calibration_version",type=int)!=(current.version if current else 0):
            raise ReviewConflict("Геопривязка изменена другим редактором.")
        if not obs.active or obs.start_year is None or obs.end_year is None or not obs.citation_id or not obs.map_page_id:
            raise ReviewConflict("Необходима действующая датированная историческая карта.")
        citation,article,source=_locked_source(db,obs.citation_id)
        locked_rows(db,select(ArchivePage.id).where(ArchivePage.id==obs.map_page_id))
        page=historical_map_page(db,citation)
        if (not page or page.id!=obs.map_page_id or page.revision!=obs.map_page_revision or page.sha256!=obs.map_page_sha256
            or page.locator!=obs.map_page_locator or not db.execute(_public_query().with_only_columns(Observation.id).where(Observation.id==obs.id)).scalar_one_or_none()):
            raise ReviewConflict("Исходное свидетельство или точный открытый оригинал перестали действовать.")
        # Read the original once only on explicit administrative confirmation.
        # The browser may rotate EXIF images; such scans are not supported.
        if sha256(page.scan_data).hexdigest()!=page.sha256:
            raise ReviewConflict("Контрольная сумма оригинала не совпадает.")
        try:
            with Image.open(BytesIO(page.scan_data)) as image:
                if image.size!=(page.width,page.height) or image.getexif().get(274,1)!=1:
                    raise ValueError("Поворот EXIF или неверные размеры: требуется корректно подготовленный оригинал.")
        except (OSError,UnidentifiedImageError,Image.DecompressionBombError,SyntaxError) as exc:
            raise ValueError("Не удалось проверить точный оригинал.") from exc
        controls=[{key:form.get(f"{role}_{key}") for key in ("x","y","lat","lon","reference")} for role in ROLES]
        rect=crop_bounds(page.width,page.height,tuple(form.get(k) for k in CROP_FIELDS))
        data=fit_calibration(page.width,page.height,controls,form.get("uncertainty_m"),crop=rect)
        if rect:_crop_png(page.scan_data,page.width,page.height,page.sha256,rect)
        data["basis"]=_text(form.get("basis"),"Основание подготовки растра и проверки",1000)
        if form.get("confirm_north_up")!="yes":
            raise ValueError("Подтвердите проверку северной ориентации, единого масштаба и оснований.")
        if current and current.active and all(getattr(current,k)==v for k,v in data.items()):return current,False
        if current and current.active:current.active=False
        row=Calibration(observation_id=obs.id,observation_version=obs.version,version=(current.version+1 if current else 1),
                        active=True,reviewed_by=actor.id,reviewed_at=datetime.utcnow(),**data)
        db.add(row);db.flush();_audit(db,actor,obs,row,"confirm")
        return row,True


def withdraw_calibration(db,actor_id,entity_id,observation_id,form):
    with db.begin_nested():
        actor,obs=_locked_observation(db,actor_id,entity_id,observation_id,form.get("observation_version",type=int))
        row=current_calibration(db,obs)
        if not row or row.version!=form.get("calibration_version",type=int):
            raise ReviewConflict("Геопривязка изменена.")
        if not row.active:return False
        row.active=False;_audit(db,actor,obs,row,"withdraw");return True


def _public_calibration_query():
    # Keep all existing witness/scan/citation predicates. Match exact witness
    # version and image dimensions, and avoid loading archived BLOBs by default.
    return (_public_query()
        .join(Calibration,and_(Calibration.observation_id==Observation.id,Calibration.observation_version==Observation.version))
        .join(ArchivePage,ArchivePage.id==Observation.map_page_id)
        .where(Observation.kind=="historical_map",Observation.start_year.is_not(None),Observation.end_year.is_not(None),
               Calibration.active.is_(True),Calibration.width==ArchivePage.width,Calibration.height==ArchivePage.height)
        .with_only_columns(Calibration,maintain_column_froms=True))


def public_calibrations(db,observation_ids,start,end):
    if not observation_ids or start is None or end is None:return {},False
    rows=db.scalars(_public_calibration_query().where(Observation.id.in_(observation_ids),
        Observation.end_year>=start,Observation.start_year<=end).order_by(Calibration.id).limit(MAX_OVERLAYS+1)
        .execution_options(populate_existing=True)).all()
    if len(rows)>MAX_OVERLAYS:return {},True
    result={}
    for row in rows:
        if row.observation_id in result:return {},True
        result[row.observation_id]=row
    return result,False


def public_calibration_bytes(db,calibration_id,version):
    # One SQL statement: a live exact calibration and scan must both pass
    # current publication/visibility checks at the moment of image delivery.
    row=db.execute(_public_calibration_query().with_only_columns(ArchivePage.media_type,ArchivePage.scan_data,
        ArchivePage.sha256,Calibration.width,Calibration.height,*(getattr(Calibration,k) for k in CROP_FIELDS),maintain_column_froms=True)
        .where(Calibration.id==calibration_id,Calibration.version==version)).one_or_none()
    if row is None:return None
    try:
        rect=calibration_crop(row)
        if rect:return Scan("image/png",_crop_png(row.scan_data,row.width,row.height,row.sha256,rect))
    except ValueError:return None
    return Scan(row.media_type,row.scan_data)
