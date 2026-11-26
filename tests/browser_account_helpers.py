"""浏览器回归共用的合成账号样本、文件写入与导入助手。"""
import copy
import json

from playwright.sync_api import expect

from browser_static import fixtures

DEFAULT_ACCOUNT = 'synthetic-custom-tag-export'
TARGET_COUNT = 55
SELECTION_COUNT = 4


def account_documents(account=DEFAULT_ACCOUNT, selection_only=False):
    documents = fixtures()
    base = documents['capture']['memories'][0]
    rows = []
    for index in range(TARGET_COUNT+3):
        row = copy.deepcopy(base)
        row.update(userMemoryId=f'{account}-memory-{index:03}', memoryTagId='synthetic-game-tag',
                   isProtected=index % 7 == 0, vocal=100+index, inheritCount=index,
                   shotTime=1700000000000+index, produceCardPhaseType=2,
                   produceCard={'id': 'synthetic-card', 'upgradeCount': 2,
                                'customizes': [{'id': 'synthetic-customize', 'customizeCount': 3}]},
                   abilities=[{'id': 'synthetic-ability', 'level': 4}],
                   examBattleProduceCards=[{'id': 'synthetic-battle-card', 'upgradeCount': 1, 'customizes': []}],
                   examBattleProduceItemIds=['synthetic-battle-item'],
                   unitCharacters=[{'characterId': base['characterId'], 'liveCostumeId': 'synthetic-costume',
                                    'liveCostumeHeadId': 'synthetic-costume-head'}])
        if index % 3 != 2:
            row['isInUse'] = index % 3 == 0
        rows.append(row)
    documents['capture'].update(memories=rows, count=len(rows))
    selection_base = documents['selection']['selectionMemories'][0]
    selection_rows = []
    for index in range(SELECTION_COUNT+2):
        row = copy.deepcopy(selection_base)
        row.update(userSelectionMemoryId=f'{account}-selection-{index:03}', memoryTagId='synthetic-selection-game-tag',
                   assetId='synthetic-selection-asset', produceId='synthetic-produce', researchId='synthetic-research',
                   idolCardSkinId='synthetic-skin', grade=9, idolCardLevelLimitRank=2, idolCardPotentialRank=3,
                   vocal=100+index, dance=200+index, visual=300+index, star=5000+index,
                   vocalGrowthRatePermil=110, danceGrowthRatePermil=120, visualGrowthRatePermil=130,
                   clearedTime=1700000000000+index, lastUsedTime=1700000010000+index,
                   isProtected=index % 2 == 0, isPrimaStella=index % 2 == 1,
                   produceCards=[{'id': 'synthetic-selection-card', 'upgradeCount': 2, 'fromMemory': True,
                                  'customizes': [{'id': 'synthetic-selection-customize', 'customizeCount': 4}]}],
                   produceItems=[{'id': 'synthetic-selection-item', 'triggerCount': 2, 'reactionCount': 3}],
                   produceCustomizeItems=[{'id': 'synthetic-selection-custom-item', 'triggerCount': 4, 'reactionCount': 5}])
        selection_rows.append(row)
    documents['selection'].update(selectionMemories=selection_rows, count=len(selection_rows))
    documents.pop('selectiondetail')
    for document in documents.values():
        document.update(publicUserId=account, captured_at='2026-10-16T00:00:00.123456789Z')
    documents['selection']['captured_at'] = '2026-10-16T00:01:00.987654321Z'
    if selection_only:
        documents.pop('capture')
    return documents


def write_account(parent, name, documents):
    folder = parent/name
    for kind, document in documents.items():
        target = folder/kind/'snapshot.json'
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps(document), encoding='utf-8')
    return folder


def import_account(page, folder, account):
    page.locator('#account-directory-files').set_input_files(str(folder))
    expect(page.locator('#profile')).to_have_value('account-'+account, timeout=60000)
