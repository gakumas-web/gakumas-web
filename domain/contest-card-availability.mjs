import {contestEngineMap} from './contest-engine-map.mjs';
import {contestSimulationReference} from './catalog-contests.mjs';

// 旧映射没有隔离表。只识别已核对的体力 4 定义，不按卡名或编号永久禁用。
const base={id:'p_card-02-sup-3_182',upgradeCount:0};
const key=JSON.stringify([base.id,base.upgradeCount]);
const oldFingerprints=new Set([
  '81d9a755f94eca021ca225339730887aef7f50dc3b7f62b5d381b5249f3ef123', // 已部署站点
  '825556574fe288307ffc9cbc8dc41e6afa55712d164dad47b42aa371194cd95d', // 源码基线
]);

export function contestCardIssue(reference,mapping=contestEngineMap){
  if(reference?.id!==base.id||reference.upgradeCount!==base.upgradeCount)return null;
  const record=contestSimulationReference('card',base).record;
  if(record?.definition?.stamina!==2)return null;
  const quarantine=mapping.quarantinedCards?.[key],mapped=mapping.cards[key];
  const isolated=!mapped&&quarantine?.id===base.id&&quarantine.upgradeCount===0&&quarantine.reason==='stamina_mismatch'
    &&quarantine.engineId===801&&quarantine.sourceCost===2&&quarantine.engineCost===4;
  if(!isolated&&!(mapped?.[0]===801&&oldFingerprints.has(mapped[1])))return null;
  return {kind:'card',name:record.name,reason:'stamina_mismatch',sourceCost:2,engineCost:4};
}
export const currentContestCardIssue=()=>contestCardIssue(base);

// 已选槽位先于去重和转换判定，不能让另一张强化卡悄悄代替固定项。
export function contestLoadoutIssue(memories,stage){
  const plan=({2:'ProducePlanType_Plan1',3:'ProducePlanType_Plan2',4:'ProducePlanType_Plan3'})[memories[0]?.planType];
  for(const memory of memories)for(const card of memory?.examBattleProduceCards??[]){
    const issue=contestCardIssue(card);if(issue)return issue;
  }
  for(const deck of stage?.decks??[])if(deck.planType===plan)for(const card of deck.produceCards){
    const issue=contestCardIssue(card);if(issue)return issue;
  }
  return null;
}

export function rejectContestCardIssue(issue,code='unsupported_entities'){
  if(issue)throw Object.assign(new Error(code),{code,details:[issue]});
}
