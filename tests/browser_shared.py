"""Browser integration against a simulated Supabase HTTP API; no live credentials.
Run: python tests/browser_shared.py (requires playwright and Chromium).
"""
import json
import threading
import uuid
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
seed = (ROOT / 'tests/fixtures/legacy-seed.sql').read_text().split('$catalog$')[1]
catalog = json.loads(seed)
logs, counts = {}, {}
team_counts = {'갑조':counts,'을조':{},'병조':{}}
copy_snapshots = []
adjustment_requests = {}
catalog_version = 1
server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(ROOT)))
threading.Thread(target=server.serve_forever, daemon=True).start()

def respond(route):
    global catalog_version, catalog
    request = route.request
    path = request.url.split('.supabase.co', 1)[1]
    body = request.post_data_json if request.post_data else {}
    status, result = 200, None
    if path.startswith('/auth/v1/signup'):
        assert 'email' not in body
        result = {'access_token':'test-access-token', 'refresh_token':'test-refresh', 'expires_in':3600, 'user':{'id':str(uuid.uuid4())}}
    elif path.startswith('/auth/v1/user'):
        result = {'id':str(uuid.uuid4())}
    elif path.startswith('/rest/v1/rpc/get_app_catalog'):
        result = {'data':catalog,'version':catalog_version}
    elif path.startswith('/rest/v1/work_log_copies'):
        result = copy_snapshots[-1:]
    elif path.startswith('/rest/v1/app_catalog'):
        result = [{'data':catalog,'version':catalog_version}]
    elif path.startswith('/rest/v1/rpc/team_usage_counts'):
        result=team_counts[body['p_team']]
    elif path.startswith('/rest/v1/rpc/adjust_usage_count'):
        team,key,delta,identifier=body['p_team'],body['p_item_key'],body['p_delta'],body['p_request_id']
        if identifier not in adjustment_requests:
            team_counts[team][key]=max(0,team_counts[team].get(key,0)+delta)
            adjustment_requests[identifier]=body
        result=team_counts[team]
    elif path.startswith('/rest/v1/rpc/latest_team_copy'):
        rows=[copy for copy in copy_snapshots if copy.get('team','갑조')==body['p_team']]
        copy=rows[-1] if rows else None
        result=dict(id=copy['log_id'],version=copy['log_version'],body=copy['body'],state=copy['state'],updated_at=copy['copied_at'],team=body['p_team']) if copy else None
    elif path.startswith('/rest/v1/rpc/shared_usage_counts'):
        result = counts
    elif path.startswith('/rest/v1/work_logs'):
        if '&id=in.(' in path:
            ids = path.split('&id=in.(')[1].rstrip(')').split(',')
            result = [logs[identifier] for identifier in ids if identifier in logs]
        elif '&id=eq.' in path:
            log = logs.get(path.split('&id=eq.')[1])
            result = [log] if log else []
        else:
            result = [dict(id=log['id'],version=log['version'],updated_at=log['updated_at']) for log in reversed(list(logs.values()))]
    elif path.startswith('/rest/v1/rpc/save_work_log'):
        identifier = body['p_id']
        team=body.get('p_team','갑조');target_counts=team_counts[team]
        existing = logs.get(identifier)
        if body['p_expected_version'] != (existing['version'] if existing else 0) or (existing and existing.get('team','갑조')!=team):
            status, result = 409, {'message':'VERSION_CONFLICT'}
        else:
            events = set(existing.get('events',[]) if existing else [])
            for key in body['p_keys'] or []:
                if key not in events:
                    target_counts[key] = target_counts.get(key,0)+1
                    events.add(key)
            logs[identifier] = dict(id=identifier,team=team,body=body['p_body'],state=body['p_state'],version=body['p_expected_version']+1,updated_at='2026-11-01T04:00:00Z',events=list(events))
            if body['p_keys'] is not None:
                copy_snapshots.append(dict(team=team,log_id=identifier,log_version=logs[identifier]['version'],body=body['p_body'],state=body['p_state'],copied_at='2026-11-01T04:00:00Z'))
            result = dict(version=logs[identifier]['version'],updated_at=logs[identifier]['updated_at'],counts=target_counts)
    elif path.startswith('/rest/v1/rpc/save_app_catalog'):
        if body['p_expected_version'] != catalog_version:
            status, result = 409, {'message':'VERSION_CONFLICT'}
        else:
            catalog = body['p_data'];catalog_version += 1;result=catalog_version
    else:
        raise AssertionError(path)
    route.fulfill(status=status, content_type='application/json', body=json.dumps(result))

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path='/usr/bin/chromium', headless=True, args=['--no-sandbox'])
    contexts=[browser.new_context(permissions=['clipboard-read','clipboard-write']) for _ in range(2)]
    first,second=[context.new_page() for context in contexts]
    errors=[]
    for page in [first,second]:
        page.clock.set_fixed_time(1789430400)  # 2026-09-15 in Seoul.
        page.route('https://*.supabase.co/**',respond)
        page.on('pageerror',lambda error:errors.append(str(error)))
    url=f'http://127.0.0.1:{server.server_port}/index.html'
    first.goto(url);first.wait_for_function("!document.querySelector('#workspace').disabled")
    assert first.locator('#shared-tools,#save-log,#catalog-dialog,#cloud-mode').count()==0
    assert first.locator('#last-copied').inner_text()==''
    spring=first.locator('[data-inspection-group="2"]')
    assert spring.evaluate("""row => {
      for (const [field,value] of Object.entries({start:'2026-09-01',end:'2026-09-30'})) {
        const input = row.querySelector(`[data-period=${field}]`);
        input.value = value;
        input.dispatchEvent(new Event('change',{bubbles:true}));
      }
      return !document.querySelector('#inspection-loading').hidden;
    }""")
    first.wait_for_function("inspectionDateSave===null")
    assert not first.locator('#inspection-loading').is_visible()
    settings_records = [log for log in logs.values() if log['state'].get('kind')=='inspection-periods']
    assert len(settings_records)==1 and settings_records[0]['version']==1
    assert not first.locator('#inspection-save-status').is_visible()
    second.goto(url);second.wait_for_function("!document.querySelector('#workspace').disabled")
    second.locator('[data-team="을조"]').click()
    second.wait_for_function("!document.querySelector('#workspace').disabled")
    spring_on_second=second.locator('[data-inspection-group="2"]')
    assert 'is-active' in (spring_on_second.get_attribute('class') or '').split()
    assert spring_on_second.locator('[data-period=start]').input_value()=='2026-09-01'
    assert spring_on_second.locator('[data-period=end]').input_value()=='2026-09-30'
    spring_on_second.get_by_role('button',name='해빙기 대비 안전점검 날짜 초기화').click()
    second.wait_for_function("inspectionDateSave===null")
    second.locator('[data-team="병조"]').click()
    second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert 'is-active' not in (spring_on_second.get_attribute('class') or '').split()
    assert spring_on_second.locator('[data-period=end]').input_value()==''
    second.locator('[data-team="갑조"]').click()
    second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert not second.locator('#inspection-save-status').is_visible()
    first.reload();first.wait_for_function("!document.querySelector('#workspace').disabled")
    assert all(field.input_value()=='' for field in spring.locator('input[type=date]').all())
    assert first.locator('#last-copied').inner_text()=='' and not copy_snapshots and not counts

    assert first.locator('#misc-items button span:last-child').all_text_contents()==['서무업무','전력량 검침','안전점검의 날','소화기 점검','음주측정기 점검','소방점검 입회','바닥왁스 작업 입회']
    assert first.locator('#misc-items .number').all_text_contents()==[str(i) for i in range(1,8)]
    first.locator('#misc-select-6').click()
    first.locator('#items button').first.click()
    summer=first.locator('[data-inspection-group="0"]')
    winter=first.locator('[data-inspection-group="1"]')
    summer_items=first.locator('#inspection-panel-0')
    winter_items=first.locator('#inspection-panel-1')
    assert first.locator('section.card[aria-labelledby="inspection-heading"]').get_by_role('checkbox').count()==0
    assert first.locator('section[aria-labelledby="inspection-picker-heading"]').locator('#inspection-panels').count()==1
    assert first.locator('#inspection-options input[type=date]:enabled').count()==12
    facility=first.locator('[data-inspection-group="4"]')
    facility.locator('[data-period=start]').fill('2026-09-10')
    facility.locator('[data-period=end]').fill('2026-09-15')
    assert facility.locator('.inspection-deadline').inner_text()=='D-Day', first.evaluate('({today:inspectionToday(),period:inspectionPeriods[4],days:inspectionDaysLeft(4),now:new Date().toISOString()})')
    assert 'is-active' in (facility.get_attribute('class') or '').split()
    first.locator('#inspection-panel-4 .item').first.click()
    assert '시설물 일제 안전점검(2026.09.10 ~ 2026.09.15)' in first.locator('#output').input_value()
    facility.locator('[data-period=end]').fill('2026-09-14')
    assert facility.locator('.inspection-deadline').inner_text()=='D+1'
    assert 'is-active' not in (facility.get_attribute('class') or '').split()
    assert '시설물 일제 안전점검' not in first.locator('#output').input_value()
    facility.get_by_role('button',name='시설물 일제 안전점검 날짜 초기화').click()
    assert 'is-active' not in (facility.get_attribute('class') or '').split()
    assert not facility.locator('.inspection-deadline').is_visible()

    winter.locator('[data-period=start]').fill('2026-09-16')
    winter.locator('[data-period=end]').fill('2027-03-15')
    assert 'is-active' not in (winter.get_attribute('class') or '').split()
    assert not winter_items.is_visible()
    winter.locator('[data-period=start]').fill('2026-09-15')
    assert 'is-active' in (winter.get_attribute('class') or '').split()
    assert first.locator('#inspection-options > :first-child').get_attribute('data-inspection-group')=='1'
    assert not summer_items.is_visible()
    summer.locator('[data-period=start]').fill('2026-03-25')
    assert 'is-active' not in (summer.get_attribute('class') or '').split()
    summer.locator('[data-period=end]').fill('2026-10-15')
    assert 'is-active' in (summer.get_attribute('class') or '').split()
    assert summer.locator('.inspection-deadline').inner_text()=='D-30'
    summer_items.locator('.item').first.click()
    assert first.locator('#inspection-options > :nth-child(2)').get_attribute('data-inspection-group')=='1'
    assert winter.locator('[data-period=start]').get_attribute('aria-label')=='겨울철 대비 안전점검 시작일'
    assert winter.locator('[data-period=end]').get_attribute('aria-label')=='겨울철 대비 안전점검 종료일'
    assert winter.locator('.inspection-date-range').inner_text().strip()=='~'
    assert winter.locator('.inspection-reset-dates svg').is_visible()
    winter_items.locator('.item').first.click()
    assert summer_items.is_visible() and winter_items.is_visible()
    assert summer_items.get_by_role('heading',name='여름철 대비 안전점검').is_visible()
    assert winter_items.get_by_role('heading',name='겨울철 대비 안전점검').is_visible()
    summer_item=summer_items.locator('.item[aria-pressed=true]').inner_text()
    assert summer_items.locator('.inspection-selected span').inner_text()==summer_item
    summer_items.get_by_role('button',name='여름철 대비 안전점검 항목 선택 해제').click()
    assert not summer_items.locator('.inspection-selected').is_visible()
    assert winter_items.locator('.inspection-selected').is_visible()
    assert '여름철 대비 안전점검' not in first.locator('#output').input_value()
    summer_items.get_by_role('button',name=summer_item,exact=True).click()
    assert summer_items.bounding_box()['y']==winter_items.bounding_box()['y']
    training_height=first.locator('[aria-labelledby="list-heading"]').bounding_box()['height']
    assert first.locator('#inspections').bounding_box()['height']==training_height
    assert summer_items.bounding_box()['height']==winter_items.bounding_box()['height']==training_height
    assert '여름철 대비 안전점검(2026.03.25 ~ 2026.10.15)' in first.locator('#output').input_value()
    assert '겨울철 대비 안전점검(2026.09.15 ~ 2027.03.15)' in first.locator('#output').input_value()
    winter_item=winter_items.locator('.item[aria-pressed=true]').inner_text()
    winter.locator('[data-period=start]').fill('2026-09-16')
    assert summer_items.is_visible() and not winter_items.is_visible()
    assert winter.locator('input[type=date]:enabled').count()==2
    assert '겨울철 대비 안전점검' not in first.locator('#output').input_value()
    assert first.evaluate('captureState().pausedInspectionSelections[1]')==0
    assert '1' not in first.evaluate('captureState().appliedInspections')
    winter.locator('[data-period=start]').fill('2026-09-15')
    assert winter_items.locator('.item[aria-pressed=true]').inner_text()==winter_item
    assert winter_items.locator('.inspection-selected span').inner_text()==winter_item
    assert '겨울철 대비 안전점검(2026.09.15 ~ 2027.03.15)' in first.locator('#output').input_value()
    winter.get_by_role('button',name='겨울철 대비 안전점검 날짜 초기화').click()
    assert all(field.input_value()=='' and field.is_enabled() for field in winter.locator('input[type=date]').all())
    assert 'is-active' not in (winter.get_attribute('class') or '').split()
    assert not winter_items.is_visible()
    assert '겨울철 대비 안전점검' not in first.locator('#output').input_value()
    assert '여름철 대비 안전점검(2026.03.25 ~ 2026.10.15)' in first.locator('#output').input_value()
    winter.locator('[data-period=start]').fill('2026-09-15')
    winter.locator('[data-period=end]').fill('2027-03-15')
    assert winter_items.locator('.item[aria-pressed=true]').inner_text()==winter_item
    first.locator('#output-heading').click();first.locator('#misc-select-0').click()
    text=first.locator('#output').input_value()
    assert '\n  - ' in text and '◦' not in text
    first.locator('#output').focus();first.locator('#output').evaluate('(el)=>el.setSelectionRange(0,12)')
    dialogs=[];first.once('dialog',lambda dialog:(dialogs.append(dialog.message),dialog.accept()))
    first.locator('#output').press('Control+c')
    assert dialogs==['업무일지 내용은 아래 "복사" 버튼을 눌러 복사해 주세요.']
    assert text.index('* 근골격계질환 대비 스트레칭 실시') < text.index('* 분소행정업무처리') < text.index('* 위험예지훈련 실시')
    assert text.index('* 변전소 전력량 검침') < text.index('작업 후 :')
    first.locator('#misc-select-6').click()
    assert '* 분소행정업무처리' not in first.locator('#output').input_value()
    assert '* 변전소 전력량 검침' in first.locator('#output').input_value()
    first.locator('#misc-select-6').click()
    assert first.locator('#output').input_value().count('* 분소행정업무처리')==1
    first.locator('#output').fill(first.locator('#output').input_value()+'\n공유 메모')
    first.locator('#copy').click();first.wait_for_function("!document.querySelector('#copy').disabled")
    assert first.locator('#last-copied').inner_text().startswith('최근 복사 · ')
    assert counts=={'일상|1':1,'inspection:0:0':1,'inspection:1:0':1}
    assert first.evaluate('navigator.clipboard.readText()')==first.locator('#output').input_value()
    copied_body=first.locator('#output').input_value()
    copied_date=first.locator('#last-copied').inner_text()
    first.locator('#copy').click();first.wait_for_function("!document.querySelector('#copy').disabled")
    assert counts['일상|1']==1
    # A newer saved-only document is deliberately ignored on entry.
    logs['30000000-0000-0000-0000-000000000001']=dict(id='30000000-0000-0000-0000-000000000001',version=1,body='저장만 한 초안',state=first.evaluate('captureState()'),updated_at='2026-11-02T00:00:00Z',events=[])
    second.goto(url);second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert second.locator('#output').input_value()==copied_body
    assert second.locator('#last-copied').inner_text()==copied_date
    assert second.locator('#items button[aria-pressed=true]').count()==1
    assert second.locator('.inspection-items button[aria-pressed=true]').count()==2
    assert second.locator('.inspection-selected:visible').count()==2
    assert second.locator('[data-inspection-group="1"] [data-period=end]').input_value()=='2027-03-15'
    assert second.locator('#misc-select-0').get_attribute('aria-pressed')=='true'
    assert second.locator('#misc-select-6').get_attribute('aria-pressed')=='true'
    assert second.locator('[data-inspection-group="0"] [data-period=start]').input_value()=='2026-03-25'
    second.locator('#copy').click();second.wait_for_function("!document.querySelector('#copy').disabled")
    assert counts['일상|1']==1
    # An outdated browser cannot overwrite another visitor's new copy.
    first.locator('#output').fill(copied_body+'\n충돌 수정')
    first.locator('#copy').click();first.wait_for_function("!document.querySelector('#copy').disabled")
    assert '다른 사람이 먼저' in first.locator('#cloud-status').inner_text()
    assert first.locator('#last-copied').inner_text()==copied_date
    def accept_reload(dialog):
        dialog.accept()
    first.on('dialog',accept_reload)
    first.reload();first.wait_for_function("!document.querySelector('#workspace').disabled")
    first.remove_listener('dialog',accept_reload)
    assert first.locator('#output').input_value()==copied_body
    # Changes made directly in the database are reflected on the next visit.
    catalog['training'][0][2]='DB에서 수정한 위험예지훈련'
    second.reload();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert second.locator('#items button').first.inner_text()=='DB에서 수정한 위험예지훈련'
    second.set_viewport_size({'width':390,'height':844})
    assert second.evaluate('document.documentElement.scrollWidth <= innerWidth')
    # Common content with independent counters, sorting, copied state and browser preference.
    def switch(team):
        second.locator(f'[data-team="{team}"]').click()
        second.wait_for_function("!document.querySelector('#workspace').disabled")
        assert second.locator(f'[data-team="{team}"]').get_attribute('aria-pressed')=='true'
    switch('을조')
    assert second.locator('#output').input_value()==''
    assert second.locator('#items tr td:last-child').first.inner_text()=='0회'
    assert second.locator('[data-inspection-group="0"].is-active').count()==1
    second.locator('#items button').nth(1).click();second.locator('#inspection-panel-0 .item').nth(1).click()
    second.locator('#copy').click();second.wait_for_function("!document.querySelector('#copy').disabled")
    assert team_counts['을조']=={'일상|2':1,'inspection:0:1':1}
    assert counts=={'일상|1':1,'inspection:0:0':1,'inspection:1:0':1}
    second.locator('#copy').click();second.wait_for_function("!document.querySelector('#copy').disabled")
    assert team_counts['을조']['일상|2']==1
    switch('갑조')
    assert second.locator('#items button[aria-pressed=true]').inner_text()=='DB에서 수정한 위험예지훈련'
    assert second.locator('#items tr td:last-child').first.inner_text()=='1회'
    switch('병조')
    assert second.locator('#output').input_value()==''
    assert second.locator('#items tr td:last-child').first.inner_text()=='0회'
    switch('을조')
    assert second.locator('#items button[aria-pressed=true]').inner_text()=='분전반 쇄정'
    second.reload();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert second.locator('[data-team="을조"]').get_attribute('aria-pressed')=='true'
    second.locator('#output').fill(second.locator('#output').input_value()+'\n을조 미복사 수정')
    switch('갑조');switch('을조')
    assert second.locator('#output').input_value().endswith('을조 미복사 수정')
    # Count editing must save immediately, stay team-scoped and keep rows stable.
    second.locator('.count-edit-toggle').first.click()
    cell=second.locator('[data-count-key="일상|1"]')
    date_before=second.locator('#last-copied').inner_text()
    order_before=second.locator('#items tr').evaluate_all('(rows)=>rows.map(row=>row.dataset.itemId)')
    cell.locator('[data-delta="1"]').click();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert cell.locator('.count-value').inner_text()=='1회'
    cell.locator('[data-delta="1"]').click();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert cell.locator('.count-value').inner_text()=='2회'
    assert second.locator('#items tr').evaluate_all('(rows)=>rows.map(row=>row.dataset.itemId)')==order_before
    assert counts['일상|1']==1
    inspection_cell=second.locator('[data-count-key="inspection:0:0"]')
    inspection_cell.locator('[data-delta="1"]').click();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert inspection_cell.locator('.count-value').inner_text()=='1회'
    inspection_cell.locator('[data-delta="-1"]').click();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert inspection_cell.locator('.count-value').inner_text()=='0회'
    assert inspection_cell.locator('[data-delta="-1"]').is_disabled()
    assert second.locator('#last-copied').inner_text()==date_before
    second.locator('.count-edit-toggle').first.click()
    assert second.locator('.adjust-count').count()==0
    assert second.locator('#items button').first.inner_text()=='DB에서 수정한 위험예지훈련'
    second.reload();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert second.locator('#items tr td:last-child').first.inner_text()=='2회'
    # If a response is lost after commit, retry the SAME action without double incrementing.
    second.locator('.count-edit-toggle').first.click()
    lost_once=[True]
    def lossy_adjust(route):
        if not lost_once[0]:return respond(route)
        lost_once[0]=False
        class LostResponse:
            request=route.request
            def fulfill(self,**kwargs):
                route.fulfill(status=500,content_type='application/json',body='{}')
        respond(LostResponse())
    second.route('**/rest/v1/rpc/adjust_usage_count',lossy_adjust)
    retry_cell=second.locator('[data-count-key="일상|3"]')
    retry_cell.locator('[data-delta="1"]').click();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert retry_cell.locator('.count-value').inner_text()=='0회'
    retry_cell.locator('[data-delta="1"]').click();second.wait_for_function("!document.querySelector('#workspace').disabled")
    assert retry_cell.locator('.count-value').inner_text()=='1회'
    assert team_counts['을조']['일상|3']==1
    second.locator('.count-edit-toggle').first.click()
    # Content editing applies to all teams without resetting counts or modifying an existing draft.
    original_body=first.locator('#output').input_value()
    original_date=first.locator('#last-copied').inner_text()
    counts_before=json.dumps(team_counts,sort_keys=True)
    assert first.locator('.count-edit-toggle').count()==1
    assert first.get_by_role('button',name='내용 수정',exact=True).count()==1
    def select_editor(page, kind):
        page.locator('#edit-content').click()
        page.locator('#catalog-editor').wait_for(state='visible')
        page.locator(f'[data-editor-kind="{kind}"]').click()
    select_editor(first,'training');first.locator('#training-editor').wait_for(state='visible')
    first.select_option('#training-edit-item','1')
    first.locator('#training-edit-risk').fill('수정된 위험 "항목", (공통)')
    first.locator('#training-edit-rules').fill('공통 안전수칙\n작업 전 차단 확인')
    first.locator('#save-training').click()
    first.wait_for_function("document.querySelector('#training-edit-status').textContent.includes('공통으로 저장')")
    first.locator('#close-catalog-editor').click()
    assert first.locator('#output').input_value()==original_body
    assert first.locator('#last-copied').inner_text()==original_date
    assert first.locator('#items tr[data-item-id="1"] button').inner_text()=='수정된 위험 "항목", (공통)'
    # Existing pending snapshots keep their original anchors for later inspection/misc selection.
    first.locator('#misc-select-0').click();first.locator('#misc-select-0').click()
    assert first.locator('#output').input_value()==original_body
    assert json.dumps(team_counts,sort_keys=True)==counts_before
    # Concurrent edits must not silently overwrite the database or clear the typed input.
    select_editor(first,'training');first.locator('#training-editor').wait_for(state='visible')
    first.select_option('#training-edit-item','1')
    catalog['training'][0][2]='다른 사람이 먼저 수정'
    catalog_version += 1
    first.locator('#training-edit-risk').fill('덮어쓰면 안 되는 입력')
    first.locator('#save-training').click()
    first.wait_for_function("document.querySelector('#training-edit-status').textContent.includes('다른 사람이')")
    assert first.locator('#training-edit-risk').input_value()=='덮어쓰면 안 되는 입력'
    assert catalog['training'][0][2]=='다른 사람이 먼저 수정'
    first.locator('#close-catalog-editor').click()
    select_editor(first,'training');first.locator('#training-editor').wait_for(state='visible')
    first.select_option('#training-edit-item','1')
    assert first.locator('#training-edit-risk').input_value()=='다른 사람이 먼저 수정'
    first.locator('#training-edit-risk').fill('공통 최종 위험항목')
    first.locator('#save-training').click()
    first.wait_for_function("document.querySelector('#training-edit-status').textContent.includes('공통으로 저장')")
    first.locator('#close-catalog-editor').click()
    second.reload();second.wait_for_function("!document.querySelector('#workspace').disabled")
    for team in ['갑조','을조','병조']:
        switch(team)
        assert second.locator('#items tr[data-item-id="1"] button').inner_text()=='공통 최종 위험항목'
    second.locator('#items tr[data-item-id="1"] button').click()
    assert '공통 최종 위험항목' in second.locator('#output').input_value()
    assert '공통 안전수칙\n작업 전 차단 확인' in second.locator('#output').input_value()
    assert json.dumps(team_counts,sort_keys=True)==counts_before
    select_editor(second,'training');second.locator('#training-editor').wait_for(state='visible')
    assert second.locator('#training-editor').bounding_box()['width']<=390
    second.locator('#close-catalog-editor').click()
    # Inspection and misc editors share content but preserve old body/counts and stable positions.
    unchanged_body=first.locator('#output').input_value()
    unchanged_date=first.locator('#last-copied').inner_text()
    counts_before=json.dumps(team_counts,sort_keys=True)
    select_editor(first,'inspection');first.locator('#extra-content-editor').wait_for(state='visible')
    first.select_option('#extra-edit-group','0');first.select_option('#extra-edit-item','0')
    first.locator('#extra-edit-content').fill('수정된 여름 점검 "공통"\n추가 사항')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('공통으로 저장')")
    first.locator('#close-catalog-editor').click()
    assert first.locator('#output').input_value()==unchanged_body
    assert first.locator('#last-copied').inner_text()==unchanged_date
    assert catalog['inspections'][0][2][0]=='수정된 여름 점검 "공통"\n추가 사항'
    select_editor(first,'misc');first.locator('#extra-content-editor').wait_for(state='visible')
    assert first.locator('#extra-edit-item option').first.inner_text().startswith('1. 서무업무')
    first.select_option('#extra-edit-item','0')
    first.locator('#extra-edit-content').fill('검침 관리')
    first.locator('#extra-edit-log').fill('* 수정된 검침 기록(공통)')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('공통으로 저장')")
    assert first.locator('#misc-select-0').inner_text().endswith('검침 관리')
    assert first.locator('#output').input_value()==unchanged_body
    # Old databases that never registered the office row receive an actionable error, not a wrong-row edit.
    first.select_option('#extra-edit-item','6');first.locator('#extra-edit-log').fill('* 수정된 행정업무')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('add-office-task.sql')")
    assert first.locator('#extra-edit-log').input_value()=='* 수정된 행정업무'
    first.locator('#close-catalog-editor').click()
    # Once the office row is registered, it uses the same editor and stable insertion position.
    catalog['misc'].append(['서무업무','* 분소행정업무처리'])
    select_editor(first,'misc');first.locator('#extra-content-editor').wait_for(state='visible')
    first.select_option('#extra-edit-item','6')
    first.locator('#extra-edit-content').fill('서무 업무')
    first.locator('#extra-edit-log').fill('* 수정된 분소행정업무처리')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('공통으로 저장')")
    first.locator('#close-catalog-editor').click()
    assert first.locator('#output').input_value()==unchanged_body
    second.reload();second.wait_for_function("!document.querySelector('#workspace').disabled")
    for team in ['갑조','을조','병조']:
        switch(team)
        assert second.locator('[data-inspection-group="0"].is-active').count()==1
        assert second.locator('#inspection-panel-0 .inspection-items tr[data-item-id="0"] .item').text_content()=='수정된 여름 점검 "공통"\n추가 사항'
        assert second.locator('#misc-select-0').inner_text().endswith('검침 관리')
    second.locator('#inspection-panel-0 .inspection-items tr[data-item-id="0"] .item').click()
    second.locator('#misc-select-0').click()
    second.locator('#items tr[data-item-id="1"] button').click()
    assert '수정된 여름 점검 "공통"\n추가 사항' in second.locator('#output').input_value()
    assert '* 수정된 검침 기록(공통)' in second.locator('#output').input_value()
    second.locator('#misc-select-6').click()
    office_body=second.locator('#output').input_value()
    assert office_body.index('스트레칭 실시') < office_body.index('* 수정된 분소행정업무처리') < office_body.index('* 위험예지훈련 실시')
    assert json.dumps(team_counts,sort_keys=True)==counts_before
    select_editor(second,'inspection');second.locator('#extra-content-editor').wait_for(state='visible')
    assert second.locator('#extra-content-editor').bounding_box()['width']<=390
    second.locator('#close-catalog-editor').click()
    # A server-side save error shows its diagnostic code and keeps the user's input.
    select_editor(first,'training');first.locator('#training-editor').wait_for(state='visible')
    first.select_option('#training-edit-item','1')
    first.locator('#training-edit-risk').fill('실패해도 보존할 입력')
    first.route('**/rest/v1/rpc/save_app_catalog',lambda route:route.fulfill(status=403,content_type='application/json',body=json.dumps({'code':'42501','message':'permission denied'})))
    first.locator('#save-training').click()
    first.wait_for_function("document.querySelector('#training-edit-status').textContent.includes('42501')")
    assert first.locator('#training-edit-risk').input_value()=='실패해도 보존할 입력'
    assert catalog['training'][0][2]=='공통 최종 위험항목'
    first.locator('#close-catalog-editor').click()
    # Keep v1 database compatibility until the owner applies migration SQL.
    def legacy_api(route):
        path=route.request.url.split('.supabase.co',1)[1]
        if '/rpc/get_app_catalog' in path or '/work_log_copies?' in path or '/rpc/team_usage_counts' in path or '/rpc/latest_team_copy' in path:
            route.fulfill(status=404,content_type='application/json',body='{}')
        elif '/copy_events?' in path:
            route.fulfill(content_type='application/json',body=json.dumps([{'log_id':next(copy for copy in reversed(copy_snapshots) if copy.get('team','갑조')=='갑조')['log_id'],'copied_at':'2026-11-01T04:00:00Z'}]))
        else:respond(route)
    legacy=browser.new_page();legacy.route('https://*.supabase.co/**',legacy_api)
    legacy.goto(url);legacy.wait_for_function("!document.querySelector('#workspace').disabled")
    assert legacy.locator('#items button[aria-pressed=true]').count()==1
    assert legacy.locator('[data-team=을조]').is_disabled()
    legacy.close()
    failed=browser.new_page()
    failed.route('https://*.supabase.co/**',lambda route:route.fulfill(status=403,content_type='application/json',body='{}'))
    failed.goto(url);failed.wait_for_function("document.querySelector('#cloud-status').textContent.length > 0")
    assert failed.locator('#category').is_disabled()
    first.unroute('**/rest/v1/rpc/save_app_catalog')
    select_editor(first,'inspection')
    first.locator('#add-inspection-group').click()
    first.locator('#extra-edit-title').fill('신규 배수로 점검')
    first.locator('#extra-edit-content').fill('배수로 덮개 상태 확인')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('공통으로 저장')")
    first.locator('#add-extra-item').click()
    first.locator('#extra-edit-content').fill('집수정 이물질 확인')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('공통으로 저장')")
    first.locator('[data-editor-kind="training"]').click()
    first.locator('#add-training').click()
    assert first.locator('#training-edit-category option').all_inner_texts()==['일상','MCC','3개월','6개월','1년','수전선로','새 분류 추가…']
    first.select_option('#training-edit-category','__new__')
    first.locator('#training-new-category').fill('배수 작업')
    first.locator('#training-edit-risk').fill('미끄러짐 위험')
    first.locator('#training-edit-rules').fill('미끄럼 방지 안전화 착용')
    first.locator('#save-training').click()
    first.wait_for_function("document.querySelector('#training-edit-status').textContent.includes('공통으로 저장')")
    first.locator('[data-editor-kind="misc"]').click()
    first.locator('#add-extra-item').click()
    first.locator('#extra-edit-content').fill('신규 기타업무')
    first.locator('#extra-edit-log').fill('* 배수로 순회 확인')
    first.locator('#save-extra-content').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent.includes('공통으로 저장')")
    first.locator('#close-catalog-editor').click()
    new_group=first.locator('[data-inspection-group="6"]')
    new_group.locator('[data-period=start]').fill('2026-09-01')
    new_group.locator('[data-period=end]').fill('2026-09-30')
    first.wait_for_function("inspectionDateSave===null")
    second.reload()
    second.wait_for_function("!document.querySelector('#workspace').disabled")
    second.select_option('#category','배수 작업')
    assert second.locator('#items .item').inner_text()=='미끄러짐 위험'
    assert second.locator('#inspection-panel-6 .item').all_inner_texts()==['배수로 덮개 상태 확인','집수정 이물질 확인']
    assert '신규 기타업무' in second.locator('#misc-items').inner_text()
    before_delete = json.dumps(copy_snapshots,ensure_ascii=False,sort_keys=True)
    counts_at_delete = json.dumps(team_counts,sort_keys=True)
    select_editor(first,'inspection')
    assert first.locator('#add-inspection-group').inner_text()=='+ 점검 종류'
    first.select_option('#extra-edit-group','6')
    first.select_option('#extra-edit-item','1')
    first.once('dialog',lambda dialog:dialog.dismiss())
    first.locator('#delete-extra-item').click()
    assert first.locator('#extra-edit-item option[value="1"]').count()==1
    first.once('dialog',lambda dialog:dialog.accept())
    first.locator('#delete-extra-item').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent==='삭제했습니다.'")
    assert first.locator('#inspection-panel-6 .item').all_inner_texts()==['배수로 덮개 상태 확인']
    first.once('dialog',lambda dialog:dialog.accept())
    first.locator('#delete-inspection-group').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent==='삭제했습니다.'")
    assert not first.locator('[data-inspection-group="6"]').is_visible()
    first.locator('[data-editor-kind="training"]').click()
    first.select_option('#training-edit-item','1')
    first.once('dialog',lambda dialog:dialog.accept())
    first.locator('#delete-training').click()
    first.wait_for_function("document.querySelector('#training-edit-status').textContent==='삭제했습니다.'")
    first.locator('[data-editor-kind="misc"]').click()
    first.select_option('#extra-edit-item','7')
    first.once('dialog',lambda dialog:dialog.accept())
    first.locator('#delete-extra-item').click()
    first.wait_for_function("document.querySelector('#extra-edit-status').textContent==='삭제했습니다.'")
    first.locator('#close-catalog-editor').click()
    second.reload()
    second.wait_for_function("!document.querySelector('#workspace').disabled")
    second.select_option('#category','일상')
    assert second.locator('#items [data-item-id="1"]').count()==0
    assert not second.locator('[data-inspection-group="6"]').is_visible()
    assert second.locator('#misc-select-7').count()==0
    assert json.dumps(copy_snapshots,ensure_ascii=False,sort_keys=True)==before_delete
    assert json.dumps(team_counts,sort_keys=True)==counts_at_delete
    assert not errors,errors
    browser.close()
server.shutdown()
print('PASS: removed unused controls; copy-only saving/counts; recent copy date; restored selections/dates/body; duplicate prevention; conflicts; DB content editing; legacy compatibility; mobile layout. (Simulated HTTP API)')
