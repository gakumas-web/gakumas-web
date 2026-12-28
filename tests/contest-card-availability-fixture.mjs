// 独立固定两份旧映射和隔离表，不随正式映射恢复而失去回归场景。
export function availabilityMapping(base,scenario){
  const key=JSON.stringify([base.id,base.upgradeCount]);
  if(scenario==='deployed')return {cards:{[key]:[801,'81d9a755f94eca021ca225339730887aef7f50dc3b7f62b5d381b5249f3ef123']}};
  if(scenario==='source')return {cards:{[key]:[801,'825556574fe288307ffc9cbc8dc41e6afa55712d164dad47b42aa371194cd95d']}};
  if(scenario!=='quarantine')throw new Error('unknown_mapping_scenario');
  return {cards:{},quarantinedCards:{[key]:{id:base.id,upgradeCount:0,engineId:801,reason:'stamina_mismatch',sourceCost:2,engineCost:4,
    fingerprint:'dcfd5892edaba95cdea2ed4a451cd832c350c7e1283806bc03afebe021908517',
    engineFingerprint:'a47dd91803da858d8202511a8a214382189691fd1af34fe3f8d94f2d9bb035e7'}}};
}

// 合成账号和卡片；舞台参考与评级规则由调用者从公开测试资料传入。
export function availabilityFixture(communityRules,stage,stamina=2){
  const id='p_card-02-sup-3_182',planType=stage.planType;
  const base={id,upgradeCount:0,customizes:[]},enhanced={...base,upgradeCount:1},exclusive={...base,id:'exclusive'};
  const cards=[exclusive,base,enhanced].map(ref=>({...ref,name:ref.id===id?'頭上に注意！':'専用',rarity:'ProduceCardRarity_Ssr',category:'ProduceCardCategory_ActiveSkill',images:{},descriptions:[],playEffects:[],
    definition:{planType,stamina,...(ref.id===id?{originSupportCardId:'support',noDeckDuplication:true}:{originIdolCardId:'idol'})}}));
  const master={communityRules,tables:{ProduceCard:cards,ProduceItem:[],ProduceEffect:[{id:'reward',definition:{produceRewards:[{resourceType:'ProduceResourceType_ProduceCard',resourceId:id}]}}],ProduceExamEffect:[],ProduceSkill:[],MemoryAbility:[]},
    idols:{cards:[{id:'idol',characterId:'hski',planType,rarity:'IdolCardRarity_Ssr'}]},supports:{cards:[{id:'support',events:[{unlockLevel:1,effectIds:['reward']}]}]},
    contests:{tables:{PvpRateConfig:[{id:'pvp_rate_config-53',stages:[{planType,turn:stage.turn,produceItemIds:[]}]}]},stagePresets:[stage.preset]}};
  const params={vocal:1000,dance:1200,visual:900,stamina:40};
  const memories=[base,enhanced].map((card,index)=>({key:`memory-${index}`,userMemoryId:`memory-${index}`,characterId:'hski',idolCardId:'idol',planType:2,grade:15,...params,power:100,abilities:[],unitCharacters:[],produceCard:exclusive,examBattleProduceCards:[exclusive,card],examBattleProduceItemIds:[]}));
  const context={memories,stage,idolCards:[{idolCardId:'idol',levelLimitRank:0,potentialRank:0}],supportCards:[{supportCardId:'support',level:30}],producerLevel:60};
  return {master,context,base,enhanced,constraints:{params,roles:[0,1].map(()=>({exclusiveId:'exclusive',grade:15})),items:[]}};
}
