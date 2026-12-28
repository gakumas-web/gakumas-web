import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {availabilityFixture,availabilityMapping} from './contest-card-availability-fixture.mjs';
import {contestEngineMap} from '../domain/contest-engine-map.mjs';
import {installMaster,contestCustomizationCatalog,contestSimulationReference} from '../domain/catalog.mjs';
import {contestCardIssue,contestLoadoutIssue} from '../domain/contest-card-availability.mjs';
import {recommendationMemories} from '../domain/contest-recommendations.mjs';
import {createContestSimulationController} from '../application/contest-simulation-controller.mjs';
import {createContestRecommendationController} from '../application/contest-recommendation-controller.mjs';
import {startContestRecommendations} from '../application/contest-recommendation-client.mjs';
import {startContestSimulation} from '../application/contest-simulation-client.mjs';
import {optimizationChoiceCatalog,buildContestOptimizationInput} from '../application/contest-optimization-input.mjs';
import {createLoadoutPackage,inspectLoadoutPackage,materializeLoadoutImport} from '../application/contest-loadout-package.mjs';
import {createContestDraft,revalidateContestDraft} from '../application/contest-drafts.mjs';

const read=name=>JSON.parse(readFileSync(new URL(`./fixtures/public-data/${name}.json`,import.meta.url)));
const {communityRules}=read('reference-data'),stage={...read('contest-stage-capabilities').stages[0],seasonNumber:53,stageNumber:1};
const {context,base,enhanced,constraints}=availabilityFixture(communityRules,stage),{memories}=context;
const install=cost=>installMaster(availabilityFixture(communityRules,stage,cost).master);
const mismatch=error=>error.details?.[0]?.reason==='stamina_mismatch';
const scenarios=['deployed','source','quarantine'];
function useMapping(t,scenario){
  const {cards,quarantinedCards}=contestEngineMap;
  t.after(()=>Object.assign(contestEngineMap,{cards,quarantinedCards}));
  Object.assign(contestEngineMap,{quarantinedCards:undefined},availabilityMapping(base,scenario));
}

test('旧映射和隔离表只影响费用冲突的未强化版，重新登记后不再按编号排除',()=>{
  install(2);
  const key=JSON.stringify([base.id,0]);
  for(const scenario of scenarios){
    const mapping=availabilityMapping(base,scenario);
    assert.equal(contestCardIssue(base,mapping).reason,'stamina_mismatch');
    assert.equal(contestCardIssue(enhanced,mapping),null);
    assert.equal(contestCardIssue({...base,id:'other'},mapping),null);
  }
  assert.equal(contestCardIssue(base,{cards:{[key]:[801,'revalidated']}}),null);
  assert.equal(contestSimulationReference('card',base).record.definition.stamina,2);
  assert.deepEqual(contestCustomizationCatalog().cards.find(card=>card.id===base.id).versions,[base,enhanced]);
  install(4);
  for(const scenario of scenarios)assert.equal(contestCardIssue(base,availabilityMapping(base,scenario)),null);
});

for(const scenario of scenarios)test(`${scenario}：自选固定项在主副去重及 Worker 前拒绝，自动搜索排除冲突回忆和技能档`,async t=>{
  useMapping(t,scenario);
  install(2);
  const events=[],controller=createContestSimulationController({onEvent:event=>events.push(event),start:()=>assert.fail('不应计算')});
  await controller.run({stage,loadout:{memories},request:{}},{runs:100});
  assert.equal(events[0].type,'failed');assert.ok(mismatch(events[0].error));
  await assert.rejects(startContestSimulation({cards:[contestSimulationReference('card',base)]}).promise,mismatch);
  assert.deepEqual(recommendationMemories(memories,stage),[memories[1]]);
  assert.equal((await startContestRecommendations(context).promise).combinations,0);
  assert.deepEqual(optimizationChoiceCatalog(context).cards.find(card=>card.id===base.id).versions,[enhanced]);
  const input=buildContestOptimizationInput(context,constraints);
  assert.deepEqual(input.variants.filter(row=>row.reference.id===base.id).map(row=>row.reference),[enhanced]);
  const fixed={...stage,decks:[{planType:stage.planType,produceCards:[base]}]};
  assert.throws(()=>buildContestOptimizationInput({...context,stage:fixed},constraints),mismatch);
});

for(const scenario of scenarios)test(`${scenario}：编组导入和草稿保留原槽，重新安装资料后重查，不接受文件声明的可用性`,t=>{
  useMapping(t,scenario);
  install(2);
  const entry={stage,name:'测试',loadout:{memories,manual:{}}},data=createLoadoutPackage([entry]);
  const preview=inspectLoadoutPackage(data,context);
  assert.equal(preview[0].status,'check');assert.ok(preview[0].reasons.includes('stamina_mismatch'));
  const [saved]=materializeLoadoutImport(preview);
  assert.deepEqual(saved.loadout.memories[0].examBattleProduceCards[1],base);
  const draft=createContestDraft({stage,selected:memories,drafts:memories});
  const restored=revalidateContestDraft(draft,{stage,memories,catalog:contestCustomizationCatalog(),optimizationContext:context,ownership:{idolCardIds:new Set(['idol']),supportCardIds:new Set(['support'])}});
  assert.ok(contestLoadoutIssue(restored.state.drafts,stage));
  const search=createContestRecommendationController();assert.ok(search.setContext(context));assert.equal(search.setContext(context),false);
  install(4);assert.ok(search.setContext(context));assert.equal(contestLoadoutIssue(restored.state.drafts,stage),null);
  assert.ok(!inspectLoadoutPackage(data,context)[0].reasons.includes('stamina_mismatch'));
  data.entries[0].loadout.memories[0].examBattleProduceCards[1].available=true;
  assert.throws(()=>inspectLoadoutPackage(data,context),{code:'loadout_package_invalid'});
});
