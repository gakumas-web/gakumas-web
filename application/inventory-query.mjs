import {filterMemories} from '../domain/memories.mjs';
import {selectionEntries} from '../domain/selection-memories.mjs';
import {idolEntries,supportEntries,skinEntries} from '../domain/catalog-selectors.mjs';
import {matchesTag} from '../domain/personal-library.mjs';

export function inventoryFilters(tab,filters,library){
  return {...filters,favorites:library?.favorites[tab]??[]};
}

// 列表、页签计数和详情导航共用投影；查询不会修改筛选或账号数据。
export function inventoryValues(tab,filters,{snapshot,selectionSnapshot,library,groups}){
  if(tab==='memories'||tab==='selectionMemories'){
    const tags=key=>library?.[tab]?.[key]??[];
    const values=tab==='memories'?filterMemories(snapshot,filters,groups,memory=>tags(memory.key)):
      selectionEntries(selectionSnapshot,filters,memory=>tags(memory.key));
    return values.filter(entry=>{
      const key=tab==='memories'?entry.key:entry.memory.key;
      return matchesTag(library,tab,key,filters.customTag)&&
        (filters.ownership!=='favorites'||Boolean(library?.favorites[tab]?.includes(key)));
    });
  }
  const account=snapshot??{memories:[]},query=filters.query.trim().toLowerCase(),catalog=inventoryFilters(tab,filters,library);
  if(tab==='idolCards')return idolEntries(account,query,filters.catalogSort,catalog);
  if(tab==='supportCards')return supportEntries(account,query,filters.catalogSort,catalog);
  if(tab==='idolCardSkins')return skinEntries(account,query,catalog);
  throw new Error(`Unknown inventory tab: ${tab}`);
}
