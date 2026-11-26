import test from 'node:test';
import assert from 'node:assert/strict';
import {inventoryValues} from '../application/inventory-query.mjs';
import {createViews} from '../application/view-state.mjs';
import {emptyLibrary} from '../domain/personal-library.mjs';
import {installMaster} from '../domain/catalog.mjs';
import {memoryRecord} from './fixtures.mjs';

const memory=(key,values={})=>({...memoryRecord(),key,ordinal:0,produceCards:[],produceItems:[],...values});
const keys=(tab,values)=>values.map(entry=>tab==='memories'?entry.key:entry.memory.key);

test('两类回忆独立应用标签搜索、标签范围和收藏，保留快照与筛选',()=>{
  const library=emptyLibrary('account-synthetic-query');
  library.tags=['普通收藏','选拔收藏'];
  library.memories.shared=['普通收藏'];library.selectionMemories.shared=['选拔收藏'];
  library.favorites.memories=['shared'];library.favorites.selectionMemories=['other'];
  const context={snapshot:{memories:[memory('shared'),memory('other',{ordinal:1})]},
    selectionSnapshot:{selectionMemories:[memory('shared'),memory('other',{ordinal:1})]},library,groups:new Map()};
  const views=createViews(),before=JSON.stringify({context,views});
  assert.deepEqual(keys('memories',inventoryValues('memories',{...views.memories,query:'普通收藏'},context)),['shared']);
  assert.deepEqual(keys('selectionMemories',inventoryValues('selectionMemories',{...views.selectionMemories,query:'普通收藏'},context)),[]);
  assert.deepEqual(keys('selectionMemories',inventoryValues('selectionMemories',{...views.selectionMemories,customTag:'tag:选拔收藏'},context)),['shared']);
  for(const tab of ['memories','selectionMemories']){
    assert.deepEqual(keys(tab,inventoryValues(tab,{...views[tab],ownership:'favorites'},context)),tab==='memories'?['shared']:['other']);
    assert.deepEqual(keys(tab,inventoryValues(tab,{...views[tab],customTag:'__untagged__'},context)),['other']);
  }
  assert.equal(JSON.stringify({context,views}),before);
});

test('三类图鉴的收藏包含未持有条目，搜索归一并保持各页条件隔离',()=>{
  installMaster({tables:{ProduceCard:[],ProduceItem:[],MemoryAbility:[],ProduceSkill:[],ProduceEffect:[],ProduceExamEffect:[]},idols:{cards:[{id:'idol-a',name:'Alpha',rarity:'IdolCardRarity_Ssr'},{id:'idol-b',name:'Beta',rarity:'IdolCardRarity_Ssr'}],
    skins:[{id:'skin-a',name:'Alpha',idolCardId:'idol-a'},{id:'skin-b',name:'Beta',idolCardId:'idol-b'}]},
    supports:{cards:[{id:'support-a',name:'Alpha',rarity:'SupportCardRarity_Ssr',type:'SupportCardType_Assist',planType:'ProducePlanType_Common',characterIds:[]},{id:'support-b',name:'Beta',rarity:'SupportCardRarity_Ssr',type:'SupportCardType_Assist',planType:'ProducePlanType_Common',characterIds:[]}]}});
  const library=emptyLibrary('account-synthetic-query'),views=createViews();
  const snapshot={memories:[],idolCards:[{idolCardId:'idol-a'}],supportCards:[{supportCardId:'support-a'}],idolCardSkins:[{idolCardSkinId:'skin-a'}]};
  const fields={idolCards:'idolCardId',supportCards:'supportCardId',idolCardSkins:'idolCardSkinId'};
  for(const [tab,field] of Object.entries(fields)){
    const prefix={idolCards:'idol',supportCards:'support',idolCardSkins:'skin'}[tab];
    library.favorites[tab]=[prefix+'-b'];
    const filters={...views[tab],ownership:'favorites',query:'  BETA  '};
    const values=inventoryValues(tab,filters,{snapshot,library});
    assert.deepEqual(values.map(entry=>entry.held[field]),[prefix+'-b']);
    assert.equal(values[0].held.ownership,'unowned');
    assert.deepEqual(inventoryValues(tab,{...filters,query:'Alpha'},{snapshot,library}),[]);
    assert.equal(filters.query,'  BETA  ');
  }
});

test('未采集的两类回忆与未安装标签库保持空结果，成就和赛季不进入库存查询',()=>{
  const views=createViews();
  for(const tab of ['memories','selectionMemories']){
    assert.deepEqual(inventoryValues(tab,views[tab],{}),[]);
    assert.deepEqual(inventoryValues(tab,{...views[tab],ownership:'favorites'},{snapshot:{memories:[memory('a')]},selectionSnapshot:{selectionMemories:[memory('a')]}}),[]);
  }
  for(const tab of ['achievements','seasonSimulation'])assert.throws(()=>inventoryValues(tab,views[tab],{}),/Unknown inventory tab/);
});
