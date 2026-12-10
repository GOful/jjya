/* Supabase Auth and PostgREST over the documented HTTP APIs; no admin credentials. */
(() => {
  'use strict';
  const config = window.SUPABASE_CONFIG || {};
  const enabled = Boolean(config.enabled !== false && config.url && config.publishableKey);
  const base = enabled ? config.url.replace(/\/$/, '') : '';
  if (enabled && (!/^https:\/\/[a-z0-9-]+\.supabase\.co$/.test(base))) {
    throw new Error('Supabase Project URL을 확인하세요.');
  }
  if (enabled && !config.publishableKey.startsWith('sb_publishable_')) {
    let role;
    try { role = JSON.parse(atob(config.publishableKey.split('.')[1])).role; } catch (_) { /* Invalid key. */ }
    if (role !== 'anon') throw new Error('Publishable key 또는 anon public key만 사용할 수 있습니다.');
  }
  const storageKey = `jjya.auth:${base}`;
  let session = null, refreshing = null, reauthorizing = null;
  try { session = JSON.parse(sessionStorage.getItem(storageKey) || 'null'); } catch (_) { /* Memory-only session. */ }
  function keep(value) {
    session = value;
    try { value ? sessionStorage.setItem(storageKey, JSON.stringify(value)) : sessionStorage.removeItem(storageKey); } catch (_) { /* Memory-only session. */ }
  }
  async function request(path, {method = 'GET', body, token, prefer} = {}) {
    const headers = {apikey:config.publishableKey};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (prefer) headers.Prefer=prefer;
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await fetch(base + path, {method, headers, body:body === undefined ? undefined : JSON.stringify(body)});
    const text = await response.text();
    let result; try { result = text ? JSON.parse(text) : null; } catch (_) { result = null; }
    if (!response.ok) {
      const error = new Error(result?.message || result?.msg || result?.error_description || '서버 요청에 실패했습니다.');
      error.status = response.status; error.code = result?.code || null; throw error;
    }
    return result;
  }
  async function token() {
    if (!session?.access_token) throw new Error('로그인해 주세요.');
    if (!session.expires_at || session.expires_at * 1000 < Date.now() + 60000) {
      if (!refreshing) refreshing = request('/auth/v1/token?grant_type=refresh_token', {
        method:'POST',body:{refresh_token:session.refresh_token}
      }).then(value => { keep({...value, expires_at:Date.now()/1000 + value.expires_in}); return value.access_token; })
        .catch(error => { keep(null); throw error; }).finally(() => { refreshing = null; });
      return refreshing;
    }
    return session.access_token;
  }
  async function anonymousSession() {
    const value=await request('/auth/v1/signup',{method:'POST',body:{data:{}}});
    if(!value.access_token)throw new Error('익명 로그인을 활성화하세요.');
    keep({...value,expires_at:Date.now()/1000+value.expires_in});
    return value.user;
  }
  async function db(path, options = {}) {
    const access=await token();
    try{return await request('/rest/v1/'+path,{...options,token:access});}
    catch(error){
      if(error.status!==401)throw error;
      // Expired/revoked cached sessions recover once, without an extra check on every visit.
      if(session?.access_token===access){
        if(!reauthorizing)reauthorizing=anonymousSession().finally(()=>{reauthorizing=null;});
        await reauthorizing;
      }
      return request('/rest/v1/'+path,{...options,token:await token()});
    }
  }
  let teamsReady = false, catalogPromise = null;
  const CATALOG_TTL = 60000;
  let catalogFetchedAt = 0;
  // Shared settings and extra catalog entries are independent of copied logs.
  const addedContentId = '6aa70290-8e1b-48d9-9d96-41b904b2c837';
  const inspectionSettingsId = 'ac7111c5-86c4-477e-9b72-24b50fb85f11';
  const emptyAddedContent = () => ({training:[],groups:[],details:{},misc:[],deleted:[]});
  const settingsRecords = new Map();
  let settingsRead = null;
  async function readSettings(force = false) {
    if (settingsRead) return settingsRead;
    if (!force && settingsRecords.size===2) return;
    const ids = [addedContentId,inspectionSettingsId];
    settingsRead = db(`work_logs?select=id,version,state&id=in.(${ids.join(',')})`).then(rows=>{
      ids.forEach(id=>{
        const record = rows.find(row=>row.id===id) ?? null;
        // A read started before a save may return after the write has completed.
        if ((record?.version ?? 0)>=(settingsRecords.get(id)?.version ?? 0)) settingsRecords.set(id,record);
      });
    }).finally(()=>{settingsRead=null;});
    return settingsRead;
  }
  async function readAddedContent(force = false) {
    await readSettings(force);
    const record = settingsRecords.get(addedContentId);
    if (!record) return {version:0,data:emptyAddedContent()};
    if (record.state?.kind !== 'added-catalog-content') throw new Error('INVALID_CATALOG');
    return {version:record.version,data:JSON.parse(JSON.stringify(record.state.data))};
  }
  async function changeAddedContent(store, change) {
    for (let attempt=0; attempt<4; attempt++) {
      const {version,data} = await readAddedContent(attempt>0);
      const result = change(data);
      try {
        const state = {kind:'added-catalog-content',data};
        const saved = await store.save({id:addedContentId,version,body:'추가 점검 내용',state});
        settingsRecords.set(addedContentId,{version:saved.version,state});
        return result;
      } catch (error) {
        if (!error.message?.includes('VERSION_CONFLICT') || attempt===3) throw error;
      }
    }
  }
  const validTeam = team => { if(!['갑조','을조','병조'].includes(team)) throw new Error('INVALID_TEAM'); };
  async function saveCatalogEntry(store,read,write,original,next) {
    const equal=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
    for (let attempt=0; attempt<2; attempt++) {
      const catalog=await store.readCatalog({force:attempt>0});
      const item=read(catalog.data);
      if(item===undefined||(!equal(item,original)&&!equal(item,next)))throw new Error('CONTENT_VERSION_CONFLICT');
      if(equal(item,next))return next;
      const data=JSON.parse(JSON.stringify(catalog.data));write(data,next);
      try{
        const version=await db('rpc/save_app_catalog',{method:'POST',body:{p_expected_version:catalog.version,p_data:data}});
        if(!Number.isInteger(version))throw new Error('INVALID_SAVE_RESPONSE');
        catalogPromise=Promise.resolve({version,data});catalogFetchedAt=Date.now();
        return next;
      }catch(error){
        if(error.status===404)throw new Error('CONTENT_EDIT_MIGRATION_REQUIRED');
        if(!error.message?.includes('VERSION_CONFLICT'))throw error;
        if(attempt===1)throw new Error('CONTENT_VERSION_CONFLICT');
      }
    }
  }

  window.SharedStore = {
    get teamsReady() { return teamsReady; },
    enabled,
    async start() {
      if (session) {
        // Reuse a valid session; the data API still verifies every access token.
        try { await token(); if(session?.user?.id) return session.user; } catch (_) { keep(null); }
      }
      return anonymousSession();
    },
    async user() { if (!session) return null; return request('/auth/v1/user', {token:await token()}); },
    async snapshot(team = '갑조') {
      const settings = this.readInspectionPeriods(true);
      const [catalog, counts, copied, dateSettings] = await Promise.all([
        this.readExpandedCatalog(),
        this.counts(team),
        this.latestCopy(team),
        settings
      ]);
      return {catalog,counts,copied,dateSettings};
    },
    async readCatalog({force = false} = {}) {
      // Team contents are common. Share one in-flight request and cache it briefly.
      // Counts and the last copied log are never cached.
      if(!force && catalogPromise && Date.now()-catalogFetchedAt<CATALOG_TTL)return catalogPromise;
      catalogFetchedAt=Date.now();
      catalogPromise=(async()=>{
        try { return await db('rpc/get_app_catalog',{method:'POST',body:{}}); }
        catch(error) {
          if(error.status !== 404) throw error;
          const rows = await db('app_catalog?select=data,version&id=eq.true');
          if(!rows.length) throw new Error('점검 데이터 초기화를 확인하세요.');
          return rows[0];
        }
      })();
      try{return await catalogPromise;}catch(error){catalogPromise=null;throw error;}
    },
    async readExpandedCatalog({force = false} = {}) {
      const [{data:base}, {data:added}] = await Promise.all([this.readCatalog({force}),readAddedContent(force)]);
      const office = ['서무업무','* 분소행정업무처리'];
      const inspections = [...base.inspections,...added.groups].map(([name,period,items],i)=>
        [name,period,[...items,...(added.details[i] ?? [])]]);
      return {base,deleted:added.deleted ?? [],data:{
        training:[...base.training,...added.training],
        inspections,
        misc:[...base.misc,...(base.misc.length===6 && added.misc.length ? [office] : []),...added.misc]
      }};
    },
    async deleteCatalogContent(key) {
      if (!/^(?:(training|group|misc):\d+|inspection:\d+:\d+)$/.test(key)) throw new Error('INVALID_CATALOG');
      return changeAddedContent(this,data=>{
        const deleted = data.deleted ??= [];
        if (!deleted.includes(key)) deleted.push(key);
      });
    },
    async addCatalogContent(kind, {group,title,detail,categories}) {
      const {data:base} = await this.readCatalog();
      return changeAddedContent(this, data => {
        if (kind==='training') {
          const id = Math.max(...base.training.map(item=>item[0]),...data.training.map(item=>item[0]))+1;
          data.training.push([id,categories,title,detail]);
          return {item:id};
        }
        if (kind==='group') {
          data.groups.push([title,'',[detail]]);
          return {group:base.inspections.length+data.groups.length-1,item:0};
        }
        if (kind==='inspection') {
          const items = (base.inspections[group] ?? data.groups[group-base.inspections.length])?.[2];
          if (!items) throw new Error('CONTENT_VERSION_CONFLICT');
          const details = data.details[group] ??= [];
          details.push(detail);
          return {group,item:items.length+details.length-1};
        }
        if (kind==='misc') {
          data.misc.push([title,detail]);
          return {item:7+data.misc.length-1};
        }
        throw new Error('INVALID_CATALOG');
      });
    },
    async updateAddedContent(kind, {group,item,original,next}) {
      const {data:base} = await this.readCatalog();
      return changeAddedContent(this, data => {
        let items, index, current;
        if (kind==='training') {
          items = data.training;
          index = items.findIndex(row=>row[0]===item);
          current = items[index]?.slice(2);
        } else if (kind==='misc') {
          items = data.misc;
          index = item-7;
          current = items[index];
        } else {
          const baseGroup = base.inspections[group] ?? data.groups[group-base.inspections.length];
          if (item<baseGroup[2].length) {
            items = baseGroup[2];
            index = item;
          } else {
            items = data.details[group];
            index = item-baseGroup[2].length;
          }
          current = items?.[index];
        }
        if (JSON.stringify(current)!==JSON.stringify(original) && JSON.stringify(current)!==JSON.stringify(next)) {
          throw new Error('CONTENT_VERSION_CONFLICT');
        }
        items[index] = kind==='training' ? [...items[index].slice(0,2),...next] : next;
      });
    },
    async latestCopy(team = '갑조') {
      validTeam(team);
      // This request is independent of the counts/catalog requests, so it can start immediately.
      try { return await db('rpc/latest_team_copy',{method:'POST',body:{p_team:team}}); }
      catch(error) { if(error.status!==404)throw error; }
      if(team!=='갑조') throw new Error('TEAM_MIGRATION_REQUIRED');
      try {
        const rows=await db('work_log_copies?select=log_id,log_version,body,state,copied_at&order=copied_at.desc,id.desc&limit=1');
        if(!rows.length)return null;
        const copy=rows[0];
        return {id:copy.log_id,version:copy.log_version,body:copy.body,state:copy.state,updated_at:copy.copied_at};
      } catch(error) {
        if(error.status!==404)throw error;
        // Older schemas record item usage, but cannot preserve historical body edits.
        const events=await db('copy_events?select=log_id,copied_at&order=copied_at.desc,log_id.desc&limit=1');
        return events.length ? this.load(events[0].log_id) : null;
      }
    },
    async counts(team = '갑조') {
      validTeam(team);
      try { const result = await db('rpc/team_usage_counts',{method:'POST',body:{p_team:team}});teamsReady=true;return result; }
      catch(error) {
        if(error.status!==404)throw error;
        teamsReady=false;
        if(team!=='갑조')throw new Error('TEAM_MIGRATION_REQUIRED');
        return db('rpc/shared_usage_counts',{method:'POST',body:{}});
      }
    },
    async updateTraining(original,riskText,safetyRules) {
      if(!Number.isInteger(original.id)||!riskText.trim()||!safetyRules.trim())throw new Error('EMPTY_TRAINING_CONTENT');
      const next=[riskText.trim(),safetyRules.trim()];
      await saveCatalogEntry(this,
        data=>{const item=data.training.find(row=>row[0]===original.id);return item?.slice(2);},
        (data,value)=>{const item=data.training.find(row=>row[0]===original.id);item[2]=value[0];item[3]=value[1];},
        [original.riskText,original.safetyRules],next);
      return {id:original.id,risk_text:next[0],safety_rules:next[1]};
    },
    async updateInspection(original,content) {
      if(!Number.isInteger(original.typeIndex)||original.typeIndex<0||!Number.isInteger(original.itemIndex)||original.itemIndex<0||!content.trim())throw new Error('EMPTY_INSPECTION_CONTENT');
      const next=content.trim();
      await saveCatalogEntry(this,
        data=>data.inspections[original.typeIndex]?.[2]?.[original.itemIndex],
        (data,value)=>{data.inspections[original.typeIndex][2][original.itemIndex]=value;},
        original.content,next);
      return {typeIndex:original.typeIndex,itemIndex:original.itemIndex,content:next};
    },
    async updateMisc(original,title,logText) {
      if(!Number.isInteger(original.index)||original.index<0||!title.trim()||!logText.trim())throw new Error('EMPTY_MISC_CONTENT');
      const next=[title.trim(),logText.trim()];
      await saveCatalogEntry(this,
        data=>{
          if(original.index===6&&data.misc.length===6)throw new Error('OFFICE_TASK_MIGRATION_REQUIRED');
          return data.misc[original.index];
        },
        (data,value)=>{data.misc[original.index]=value;},
        [original.title,original.logText],next);
      return {index:original.index,title:next[0],logText:next[1]};
    },
    async adjustCount(team,key,delta,requestId) {
      validTeam(team);
      try{return await db('rpc/adjust_usage_count',{method:'POST',body:{p_team:team,p_item_key:key,p_delta:delta,p_request_id:requestId}});}
      catch(error){if(error.status===404)throw new Error('COUNT_EDIT_MIGRATION_REQUIRED');throw error;}
    },
    async readInspectionPeriods(force = false) {
      await readSettings(force);
      const record = settingsRecords.get(inspectionSettingsId);
      if (!record) return null;
      if (record.state?.kind !== 'inspection-periods' || !Array.isArray(record.state.periods)) {
        throw new Error('INVALID_INSPECTION_SETTINGS');
      }
      return {version:record.version,periods:record.state.periods};
    },
    async saveInspectionPeriods(initial, changes) {
      for (let attempt=0; attempt<4; attempt++) {
        const saved = await this.readInspectionPeriods(attempt>0);
        const periods = Array.from({length:Math.max(saved?.periods.length ?? 0,initial.periods.length)},(_,i)=>
          ({...initial.periods[i],...saved?.periods[i],...changes[i]?.dates}));
        try {
          const state = {kind:'inspection-periods',periods};
          const result = await this.save({
            team:'갑조',id:inspectionSettingsId,version:saved?.version ?? 0,
            body:'기간별 점검 설정',state
          });
          settingsRecords.set(inspectionSettingsId,{version:result.version,state});
          return;
        } catch (error) {
          if (!error.message?.includes('VERSION_CONFLICT') || attempt===3) throw error;
        }
      }
    },
    async load(id) {
      const rows = await db(`work_logs?select=*&id=eq.${encodeURIComponent(id)}`);
      if (!rows.length) throw new Error('저장된 일지가 없습니다.');
      return rows[0];
    },
    async save({id,version,body,state,keys = null,team = '갑조'}) {
      validTeam(team);
      if(teamsReady) return db('rpc/save_work_log_for_team',{method:'POST',body:{p_team:team,p_id:id,p_expected_version:version,p_body:body,p_state:state,p_keys:keys}});
      if(team!=='갑조')throw new Error('TEAM_MIGRATION_REQUIRED');
      return db('rpc/save_work_log',{method:'POST',body:{p_id:id,p_expected_version:version,p_body:body,p_state:state,p_keys:keys}});
    }
  };
})();
