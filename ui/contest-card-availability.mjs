import {t} from '../i18n.mjs';

export function contestCardIssueText(issue){
  return t('「{0}」未强化版暂不能模拟：资料中的体力消耗为 {1}，模拟引擎为 {2}。可改用强化版。',[issue.name,issue.sourceCost??2,issue.engineCost??4]);
}
