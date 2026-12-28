import test from 'node:test';
import assert from 'node:assert/strict';
import {createContentManager} from '../application/content-manager.mjs';
import {WEB_VERSION} from '../application/version.mjs';
import {readFile} from 'node:fs/promises';
import {contentFixture,contentTransport,memoryContentStore} from './fixtures/content.mjs';

const options={channelURL:'https://example.invalid/content/channel.json',install:()=>{}};
test('配套站点不混用新旧效果分包，错配不写缓存，启动可回到匹配频道',async()=>{
  const before=await contentFixture('before'),after=await contentFixture('after',{minimum:'0.6.9'});
  for(const [valid,wrong] of [[before,after],[after,before]]){
    const calls=[],store=memoryContentStore({...valid.bundle,origin:'local'}),installed=[];
    const config={...options,contestEffectsSha256:valid.manifest.files['effects.json'].sha256,store,
      fetcher:contentTransport(wrong,calls),install:()=>installed.push(true)};
    const manager=createContentManager(config);
    await manager.initialize();
    await assert.rejects(manager.refresh(),/content_engine_mismatch/);
    await assert.rejects(manager.importBundle(new TextEncoder().encode(JSON.stringify(wrong.bundle))),/content_engine_mismatch/);
    assert.equal(calls.length,2);assert.equal(store.writes,0);
    assert.equal(manager.status().availableVersion,null);
    assert.equal((await manager.take('effects')).testVersion,valid.manifest.version);
    const stale=memoryContentStore({...wrong.bundle,origin:'local'});
    await assert.rejects(createContentManager({...config,store:stale}).initialize(),/content_engine_mismatch/);
    assert.equal(stale.writes,0);assert.equal(installed.length,1);
    const recovered=createContentManager({...config,store:stale,fetcher:contentTransport(valid)});
    await recovered.initialize();
    assert.equal(recovered.status().version,valid.manifest.version);
    assert.equal(stale.writes,1);assert.equal(installed.length,2);
  }
});
test('配套站点允许相同效果分包的独立目录更新',async()=>{
  const one=await contentFixture('one',{stable:true}),two=await contentFixture('two',{stable:true,characters:{hski:'新名称'}});
  const store=memoryContentStore({...one.bundle,origin:'local'}),calls=[];
  const manager=createContentManager({...options,store,fetcher:contentTransport(two,calls),contestEffectsSha256:one.manifest.files['effects.json'].sha256});
  await manager.initialize();await manager.refresh();
  assert.equal(manager.status().availableVersion,'two');assert.equal(store.writes,1);
  assert.deepEqual(calls.map(row=>row.url.split('/').at(-1)),['channel.json','manifest.json','catalog.json']);
});
test('整套内容校验后才缓存，多个页面共享同一次版本获取且不携带账号信息',async()=>{
  const fixture=await contentFixture(),calls=[],store=memoryContentStore();
  const manager=createContentManager({...options,fetcher:contentTransport(fixture,calls),store});
  const [catalog,effects]=await Promise.all([manager.take('catalog'),manager.take('effects')]);
  assert.equal(catalog.releaseRevision,effects.releaseRevision);assert.equal(store.writes,1);
  assert.equal(calls.length,8);assert.equal(manager.status().version,'v1');
  for(const {url,options:request} of calls){assert.equal(request.credentials,'omit');assert.equal(request.referrerPolicy,'no-referrer');assert.equal(new URL(url).search,'');assert.equal(request.body,undefined);}
});
test('损坏新分包不会替换旧缓存或当前版本',async()=>{
  const old=await contentFixture('v1'),next=await contentFixture('v2'),store=memoryContentStore({...old.bundle,origin:'local'});
  next.files['effects.json']+=' ';
  const manager=createContentManager({...options,fetcher:contentTransport(next),store});
  await manager.initialize();await assert.rejects(manager.refresh(),/content_(hash_mismatch|too_large)/);
  assert.equal(manager.status().version,'v1');assert.equal(store.value.manifest_sha256,old.bundle.manifest_sha256);assert.equal(store.writes,0);
});
test('最低 Web 版本不满足时停止更新，不下载数据分包',async()=>{
  const old=await contentFixture('v1'),next=await contentFixture('v2',{minimum:'999.0.0'}),calls=[],store=memoryContentStore({...old.bundle,origin:'local'});
  const manager=createContentManager({...options,fetcher:contentTransport(next,calls),store});
  await manager.initialize();await assert.rejects(manager.refresh(),/content_web_too_old/);
  assert.equal(calls.length,2);assert.equal(store.writes,0);assert.equal(manager.status().version,'v1');
});
test('单卡隔离版本边界同时保护频道、本地导入和跨版本缓存，不妨碍新版读取旧资料',async()=>{
  const pkg=JSON.parse(await readFile(new URL('../package.json',import.meta.url),'utf8'));
  assert.equal(WEB_VERSION,pkg.version.split('-')[0]);
  const old=await contentFixture('before',{minimum:'0.6.5'}),next=await contentFixture('after',{minimum:'0.6.9'});
  const bytes=new TextEncoder().encode(JSON.stringify(next.bundle)),calls=[];
  const store=memoryContentStore({...old.bundle,origin:'local'});
  const legacy=createContentManager({...options,webVersion:'0.6.8',fetcher:contentTransport(next,calls),store});
  await legacy.initialize();
  await assert.rejects(legacy.refresh(),/content_web_too_old/);
  await assert.rejects(legacy.importBundle(bytes),/content_web_too_old/);
  assert.equal(calls.length,2);
  assert.equal(store.writes,0);
  assert.equal((await legacy.take('effects')).testVersion,'before');
  const current=createContentManager({...options,fetcher:contentTransport(next),store});
  assert.equal((await current.take('effects')).testVersion,'before');
  await current.importBundle(bytes);
  assert.equal(current.status().availableVersion,'after');
  const olderRestart=createContentManager({...options,webVersion:'0.6.8',fetcher:contentTransport(next),store});
  await assert.rejects(olderRestart.initialize(),/content_web_too_old/);
  assert.equal(olderRestart.status().version,null);
  assert.equal(store.writes,1);
  const restart=createContentManager({...options,fetcher:contentTransport(next),store});
  assert.equal((await restart.take('effects')).testVersion,'after');
});
test('新版本准备好后当前会话仍用旧整套数据，重新载入才切换',async()=>{
  const old=await contentFixture('v1'),next=await contentFixture('v2'),store=memoryContentStore({...old.bundle,origin:'local'});
  const manager=createContentManager({...options,fetcher:contentTransport(next),store});
  await manager.initialize();await manager.refresh();
  assert.equal(manager.status().availableVersion,'v2');assert.equal((await manager.take('catalog')).testVersion,'v1');
  const restarted=createContentManager({...options,fetcher:contentTransport(next),store});
  assert.equal((await restarted.take('effects')).testVersion,'v2');
});
test('内容源离线时使用已校验缓存，账号数据库不参与恢复',async()=>{
  const old=await contentFixture('v1'),store=memoryContentStore(old.bundle);
  const manager=createContentManager({...options,store,fetcher:async()=>{throw new Error('offline');}});
  assert.equal((await manager.take('catalog')).testVersion,'v1');
  await assert.rejects(manager.refresh());assert.equal(manager.status().version,'v1');assert.equal(store.writes,0);
});
test('本地导入优先于尚未结束的网络更新，旧网络结果不能覆盖本地版本',async()=>{
  const old=await contentFixture('v1'),remote=await contentFixture('v2'),local=await contentFixture('v3');
  const store=memoryContentStore({...old.bundle,origin:'local'}),base=contentTransport(remote);let unblock,started;
  const waiting=new Promise(resolve=>{started=resolve;});
  const manager=createContentManager({...options,store,fetcher:async(url,...args)=>{
    if(url.endsWith('/effects.json')){started();await new Promise(resolve=>{unblock=resolve;});}return base(url,...args);
  }});
  await manager.initialize();const updating=manager.refresh();await waiting;
  await manager.importBundle(new TextEncoder().encode(JSON.stringify(local.bundle)));unblock();await updating;
  assert.equal(store.value.manifest_sha256,local.bundle.manifest_sha256);assert.equal(manager.status().availableVersion,'v3');
});
test('缓存写入失败不能宣称新版本已持久化或替换已有版本',async()=>{
  const old=await contentFixture('v1'),next=await contentFixture('v2');
  const manager=createContentManager({...options,fetcher:contentTransport(next),store:{read:async()=>({...old.bundle,origin:'local'}),write:async()=>{throw new Error('quota');}}});
  await manager.initialize();await assert.rejects(manager.refresh(),/content_cache_failed/);assert.equal(manager.status().version,'v1');assert.equal(manager.status().availableVersion,null);
});
test('当前格式 1 只下载变化分包，完整缓存后重启切换并可回退',async()=>{
  const old=await contentFixture('v1',{stable:true}),next=await contentFixture('v2',{stable:true,characters:{hski:'新名称'}});
  const calls=[],store=memoryContentStore({...old.bundle,origin:'local'});
  const manager=createContentManager({...options,fetcher:contentTransport(next,calls),store});
  await manager.initialize();await manager.refresh();
  assert.deepEqual(calls.map(x=>new URL(x.url).pathname.split('/').at(-1)),['channel.json','manifest.json','catalog.json']);
  assert.equal((await manager.take('catalog')).characters.hski,'测试角色');
  assert.equal(store.writes,1);assert.equal(manager.status().availableVersion,'v2');
  const restarted=createContentManager({...options,fetcher:contentTransport(next),store});
  assert.equal((await restarted.take('catalog')).characters.hski,'新名称');
  await restarted.importBundle(new TextEncoder().encode(JSON.stringify(old.bundle)));
  const rollback=createContentManager({...options,fetcher:async()=>{throw new Error('offline');},store});
  assert.equal((await rollback.take('catalog')).characters.hski,'测试角色');
});
test('当前格式 1 仅发布身份变化时不下载分包，旧程序拒绝该合同',async()=>{
  const old=await contentFixture('v1',{stable:true}),next=await contentFixture('v2',{stable:true}),calls=[];
  const manager=createContentManager({...options,fetcher:contentTransport(next,calls),store:memoryContentStore({...old.bundle,origin:'local'})});
  await manager.initialize();await manager.refresh();assert.equal(calls.length,2);
  const incompatibleCalls=[];
  const incompatible=createContentManager({...options,webVersion:'0.4.0',fetcher:contentTransport(next,incompatibleCalls),store:memoryContentStore()});
  await assert.rejects(incompatible.initialize(),/content_web_too_old/);assert.equal(incompatibleCalls.length,2);
});
test('复用前重新校验缓存字节，损坏分包只重新获取该文件',async()=>{
  const old=await contentFixture('v1',{stable:true}),next=await contentFixture('v2',{stable:true}),calls=[];
  const cached={...old.bundle,files:{...old.bundle.files},origin:'local'};
  const store=memoryContentStore(cached),manager=createContentManager({...options,fetcher:contentTransport(next,calls),store});
  await manager.initialize();cached.files['effects.json']+=' ';
  await manager.refresh();
  assert.deepEqual(calls.map(x=>new URL(x.url).pathname.split('/').at(-1)),['channel.json','manifest.json','effects.json']);
  assert.equal(store.value.files['effects.json'],next.files['effects.json']);
});
test('当前格式 1 的变化分包失败时，已复用的部分不会形成半套新缓存',async()=>{
  const old=await contentFixture('v1',{stable:true}),next=await contentFixture('v2',{stable:true,characters:{hski:'新名称'}});
  next.files['catalog.json']+=' ';
  const store=memoryContentStore({...old.bundle,origin:'local'}),manager=createContentManager({...options,fetcher:contentTransport(next),store});
  await manager.initialize();await assert.rejects(manager.refresh(),/content_(hash_mismatch|too_large)/);
  assert.equal(store.writes,0);assert.equal(store.value.manifest_sha256,old.bundle.manifest_sha256);
});


test('公开资料进度按响应正文计数，整套校验保存后才就绪',async()=>{
  const fixture=await contentFixture(),states=[],manager=createContentManager({...options,fetcher:contentTransport(fixture),store:memoryContentStore()});
  manager.subscribe(state=>states.push(state));await manager.initialize();
  const state=manager.status();assert.equal(state.bytes,state.totalBytes);assert.ok(state.bytes>0);
  assert.ok(states.some(row=>row.phase==='downloading'&&row.bytes>0));assert.ok(states.some(row=>row.phase==='saving'));
  assert.ok(states.filter(row=>row.phase==='downloading').every(row=>row.bytes<=row.totalBytes));
});

test('资源计划不兼容时保留旧内容缓存，不在下次启动留下不可用版本',async()=>{
  const old=await contentFixture('v1'),next=await contentFixture('v2'),store=memoryContentStore({...old.bundle,origin:'local'});
  const manager=createContentManager({...options,store,fetcher:contentTransport(next),validateResources:()=>{throw new Error('image_program_update_required');}});
  await manager.initialize();await assert.rejects(manager.refresh(),/content_web_too_old/);assert.equal(store.writes,0);assert.equal(store.value.manifest_sha256,old.bundle.manifest_sha256);assert.equal(manager.status().version,'v1');
});
test('独立频道离线时从站点初始资料启动，已有资料可用且仍检查独立频道',async()=>{
  const old=await contentFixture('v1'),calls=[],store=memoryContentStore(),local=contentTransport(old,calls);
  const manager=createContentManager({...options,channelURL:'https://channel.example.invalid/channel.json',bootstrapChannelURL:'https://example.invalid/content/channel.json',store,fetcher:async(url,options)=>{
    if(new URL(url).origin==='https://channel.example.invalid'){calls.push({url,options});throw new Error('offline');}return local(url,options);
  }});
  await manager.initialize();await assert.rejects(manager.refresh(),/offline/);assert.equal(manager.status().version,'v1');assert.equal(store.value.manifest_sha256,old.bundle.manifest_sha256);assert.ok(calls.some(call=>new URL(call.url).origin==='https://channel.example.invalid'));
});
