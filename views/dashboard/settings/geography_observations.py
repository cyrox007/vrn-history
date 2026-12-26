"""Source-backed observations within the existing map administration."""
from flask import abort, flash, g, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy.exc import IntegrityError
from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import ArchivePage, HistoricalEntity, HistoricalGeographyObservation, ArticleCitation
from components.models.historical_geography_observation import KINDS, PRECISIONS
from services.dictionary import citation_choices,citation_token,_source_query
from services.geography_observations import admin_observations,save_observation,withdraw_observation,public_observation_ids,historical_map_page
from services.historical_map import MAPPABLE_ENTITY_KINDS
from services.map_calibration import current_calibration, save_calibration, withdraw_calibration, ROLES, ROLE_LABELS

class GeographyObservationAdmin(MethodView):
    def _render(self,actor,db,entity_id,observation_id=None,error=None,draft=None):
        entity=db.get(HistoricalEntity,entity_id)
        if not entity or entity.kind not in MAPPABLE_ENTITY_KINDS:abort(404)
        observation=db.get(HistoricalGeographyObservation,observation_id) if observation_id else None
        if observation_id and (not observation or observation.entity_id!=entity_id):abort(404)
        calibration_draft=draft if draft is not None and draft.get("action") in ("calibrate","withdraw_calibration") else None
        if calibration_draft is not None:draft=None
        q=request.args.get("q","").strip()[:100]; after=request.args.get("after",0,type=int)
        choices,next_after=citation_choices(db,q,after)
        citation_id=(draft.get("citation_id",type=int) if draft is not None else
                     request.args.get("citation_id",observation.citation_id if observation else None,type=int))
        citation=db.execute(_source_query().where(ArticleCitation.id==citation_id)).one_or_none() if citation_id else None
        rows,next_record=admin_observations(db,entity_id,request.args.get("record_after",0,type=int))
        live=public_observation_ids(db,[r.id for r in rows]+([observation.id] if observation else []))
        calibration=current_calibration(db,observation) if observation and observation.kind=="historical_map" else None
        return render_template("admin/settings/geography_observations.html",current_user=actor,entity=entity,
            observation=observation,rows=rows,next_record=next_record,live=live,
            choices=choices,next_after=next_after,q=q,citation=citation,citation_token=citation_token(*citation) if citation else None,
            kinds=KINDS,precisions=PRECISIONS,error=error,draft=draft,map_page=historical_map_page(db,citation[0]) if citation else None,
            calibration=calibration,calibration_draft=calibration_draft,control_roles=ROLES,control_labels=ROLE_LABELS,
            calibration_page=db.get(ArchivePage,observation.map_page_id) if observation and observation.kind=="historical_map" and observation.id in live else None)
    @admin_required
    @get_session
    def get(self,current_user,db_session,entity_id,observation_id=None):
        return self._render(current_user,db_session,entity_id,observation_id)
    @admin_required
    @get_session
    def post(self,current_user,db_session,entity_id,observation_id=None):
        try:
            if request.form.get("action")=="confirm":
                row,changed=save_observation(db_session,current_user.id,entity_id,request.form,observation_id);observation_id=row.id
            elif request.form.get("action")=="withdraw":
                changed=withdraw_observation(db_session,current_user.id,entity_id,observation_id,request.form.get("expected_version",type=int))
            elif request.form.get("action")=="calibrate":
                _,changed=save_calibration(db_session,current_user.id,entity_id,observation_id,request.form)
            elif request.form.get("action")=="withdraw_calibration":
                changed=withdraw_calibration(db_session,current_user.id,entity_id,observation_id,request.form)
            else:raise ValueError("Неизвестная операция.")
            db_session.commit();g.admin_audit_recorded=True
            flash("Свидетельство сохранено." if changed else "Нет изменений.","success")
            return redirect(url_for("admin.geography_observation",entity_id=entity_id,observation_id=observation_id))
        except PermissionError:
            db_session.rollback();abort(403)
        except (ValueError,IntegrityError) as exc:
            db_session.rollback()
            return self._render(current_user,db_session,entity_id,observation_id,
                error=str(exc) if isinstance(exc,ValueError) else "Конфликт данных. Обновите страницу.",draft=request.form),409
