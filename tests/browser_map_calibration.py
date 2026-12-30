"""Actual administrative confirmation and public Leaflet image comparison."""
import json
from urllib.parse import urljoin
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright
from components.models import Article,User
from database import SessionFactory
from test_parish_history import seed
from test_map_calibration import prepare_map,form_for,fixture_controls,CROP_FORM
from browser_geography_observations import offline_leaflet_route

def check_map_calibration(app,origin,out):
    result=[]
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            uid=uuid4().hex[:8];year=1871 if width==390 else 1971
            password="synthetic-password"
            with SessionFactory() as db:
                actor=User.create_user(db,"calibration-"+uid,"calibration-"+uid+"@example.test",password,role="admin")
                article=Article(title="Учебный источник "+uid,slug="a083-"+uid,status="published",content="<p>Учебная калибровка. Не исторические сведения.</p>",author_id=actor.id)
                db.add(article);db.flush();ids=seed(db,actor,article);username=actor.username;db.commit()
                oid,_=prepare_map(db,ids,year)
            with app.test_request_context("/"):
                login_path=url_for("auth.login")
                admin_path=url_for("admin.geography_observation",entity_id=ids["church"],observation_id=oid)
                map_path=url_for("public.historical_map")
            browser=engine.launch(headless=True)
            ctx=browser.new_context(viewport={"width":width,"height":920},has_touch=width==390)
            ctx.route("**/*",offline_leaflet_route(origin))
            try:
                admin=ctx.new_page();admin.goto(urljoin(origin,login_path),wait_until="domcontentloaded")
                admin.locator('input[name="username_or_email"]').fill(username);admin.locator('input[name="password"]').fill(password)
                with admin.expect_navigation():admin.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                admin.goto(urljoin(origin,admin_path),wait_until="domcontentloaded")
                section=admin.locator("#map-calibration");section.wait_for()
                for key,value in form_for(controls=fixture_controls(fragment=True),**CROP_FORM).items():
                    if key in {"action","observation_version","calibration_version","confirm_north_up"}:continue
                    section.locator(f'[name="{key}"]').fill(str(value))
                section.locator('[name="confirm_north_up"]').check()
                section.locator('button[value="calibrate"]').click()
                admin.get_by_role("button",name="Отозвать геопривязку").wait_for()
                assert admin.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                section.screenshot(path=str(out/f"a083-admin-{width}.png"))
                public=ctx.new_page();url=urljoin(origin,map_path)+f"?year_from={year}&year_to={year}"
                public.goto(url,wait_until="domcontentloaded")
                toggle=public.locator("#historical-overlay-toggle");toggle.wait_for()
                assert not toggle.is_checked()
                public.wait_for_function("!document.getElementById('historical-overlay-toggle').disabled")
                assert public.locator(".leaflet-image-layer").count()==0
                data=json.loads(public.locator("#historical-overlay-data").text_content());assert len(data)==1
                assert data[0]["crop"]["width"]==240 and data[0]["crop"]["height"]==200
                image_url=urljoin(origin,data[0]["image_url"])
                public.locator("#historical-map").scroll_into_view_if_needed()
                public.screenshot(path=str(out/f"a083-before-{width}.png"),full_page=True)
                toggle.check();layer=public.locator(".leaflet-image-layer")
                layer.wait_for();public.wait_for_function("document.querySelector('.leaflet-image-layer').naturalWidth===240 && document.querySelector('.leaflet-image-layer').naturalHeight===200")
                assert public.locator("#historical-overlay-status").get_by_text("Учебная калиброванная карта",exact=False).count()==1
                slider=public.locator("#historical-overlay-opacity")
                slider.focus();slider.press("Home")
                for _ in range(6):slider.press("ArrowRight")
                assert slider.input_value()=="30"
                public.wait_for_function("getComputedStyle(document.querySelector('.leaflet-image-layer')).opacity==='0.3'")
                width_before=layer.evaluate("(el)=>el.getBoundingClientRect().width")
                public.locator(".leaflet-control-zoom-in").click()
                public.wait_for_function("(w)=>document.querySelector('.leaflet-image-layer').getBoundingClientRect().width>w*1.5",arg=width_before)
                # Wait until zoom animation ends and make the intended drag
                # point genuinely visible instead of hitting the sticky search
                # bar after range-input focus scrolling (particularly Firefox).
                public.wait_for_function("!document.querySelector('#historical-map').classList.contains('leaflet-zoom-anim')")
                map_node=public.locator("#historical-map")
                map_node.evaluate("(el)=>el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
                box=map_node.bounding_box()
                x,y=box["x"]+box["width"]/2,box["y"]+box["height"]/2
                public.wait_for_function("([x,y])=>!!document.elementFromPoint(x,y)?.closest('#historical-map')",arg=[x,y])
                transform=layer.evaluate("(el)=>el.getBoundingClientRect().left")
                public.mouse.move(x,y);public.mouse.down()
                public.mouse.move(x+45,y+20,steps=6);public.mouse.up()
                public.wait_for_function("(x)=>Math.abs(document.querySelector('.leaflet-image-layer').getBoundingClientRect().left-x)>10",arg=transform)
                slider.press("End")
                public.wait_for_function("getComputedStyle(document.querySelector('.leaflet-image-layer')).opacity==='1'")
                public.screenshot(path=str(out/f"a083-after-{width}.png"),full_page=True)
                public.locator("#historical-map").screenshot(path=str(out/f"a083-map-{width}.png"))
                assert public.get_by_role("link",name="OpenStreetMap contributors").get_attribute("href")=="https://www.openstreetmap.org/copyright"
                assert public.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                toggle.uncheck();assert public.locator(".leaflet-image-layer").count()==0
                public.goto(urljoin(origin,map_path)+f"?year_from={year+1}&year_to={year+1}",wait_until="domcontentloaded")
                assert public.locator("#historical-overlay-data").count()==0
                nojs=browser.new_context(viewport={"width":width,"height":920},java_script_enabled=False)
                nojs.route("**/*",offline_leaflet_route(origin))
                try:
                    page=nojs.new_page();page.goto(url,wait_until="domcontentloaded")
                    assert page.locator("#historical-overlay-toggle").is_disabled()
                    assert page.get_by_role("link",name="Открыть точный оригинал карты",exact=False).count()==1
                    assert page.locator(".leaflet-image-layer").count()==0
                    assert page.get_by_role("link",name="Открыть проверенный фрагмент").count()==1
                    assert page.get_by_text("Фрагмент оригинала:",exact=False).count()==1
                finally:nojs.close()
                admin.get_by_role("button",name="Отозвать геопривязку").click()
                admin.get_by_text("не действует",exact=False).first.wait_for()
                assert public.request.get(image_url).status==404
                public.goto(url,wait_until="domcontentloaded")
                assert public.locator("#historical-overlay-data").count()==0
                assert public.get_by_role("link",name="Открыть точный оригинал карты",exact=False).count()==1
                result.append(dict(engine=engine.name,width=width,admin=True,fragment=True,overlay=True,opacity=True,zoom=True,pan=True,period=True,no_js=True,withdrawal=True,overflow=False))
            finally:ctx.close();browser.close()
    print("A08.3 map calibration browser:",json.dumps(result,ensure_ascii=False),flush=True)
