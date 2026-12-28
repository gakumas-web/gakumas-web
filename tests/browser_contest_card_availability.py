"""合成目录下验证赛季工作区、槽位编辑与重装；路由只提供本地静态文件。"""
import json
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def check(browser, width, language, scenario):
    page = browser.new_page(viewport={'width': width, 'height': 900})
    errors, uploads = [], []
    page.on('pageerror', lambda error: errors.append(error.stack))

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        if request.method != 'GET' or request.post_data or url.hostname != 'localhost':
            uploads.append(url.path)
            return route.abort()
        if url.path == '/':
            return route.fulfill(content_type='text/html', body='<link rel="stylesheet" href="/style.css"><main></main><aside id="detail-dialog" hidden></aside>')
        path = (ROOT / url.path.lstrip('/')).resolve()
        if not path.is_relative_to(ROOT) or path.suffix not in ('.css', '.mjs', '.json'):
            return route.abort()
        if url.path == '/domain/contest-engine-map.mjs':
            # 为页面和 Worker 返回同一场景的模块，不修改正式映射文件。
            script = path.read_text(encoding='utf-8') + """
              import {availabilityMapping} from '../tests/contest-card-availability-fixture.mjs';
              const base={id:'p_card-02-sup-3_182',upgradeCount:0};
              const mapping=availabilityMapping(base,%s);
              delete contestEngineMap.cards[JSON.stringify([base.id,base.upgradeCount])];
              Object.assign(contestEngineMap.cards,mapping.cards);
              contestEngineMap.quarantinedCards=mapping.quarantinedCards;
            """ % json.dumps(scenario)
            return route.fulfill(content_type='text/javascript', body=script)
        route.fulfill(path=path)

    page.route('**/*', serve)
    page.goto('http://localhost/', wait_until='networkidle')
    result = page.evaluate("""async lang=>{
      const {availabilityFixture}=await import('./tests/contest-card-availability-fixture.mjs');
      const {installMaster}=await import('./domain/catalog.mjs');
      const {createSeasonSimulation}=await import('./ui/season-simulation.mjs');
      (await import('./i18n.mjs')).setLocale(lang);
      const read=name=>fetch(`./tests/fixtures/public-data/${name}.json`).then(response=>response.json());
      const {communityRules}=await read('reference-data'),stage=(await read('contest-stage-capabilities')).stages[0];
      const {master,context,base}=availabilityFixture(communityRules,stage);
      const {contestEngineMap}=await import('./domain/contest-engine-map.mjs');
      const key=JSON.stringify([base.id,base.upgradeCount]);
      installMaster(master);
      const {memories}=context;
      const state={stage,selected:memories,drafts:structuredClone(memories),editing:[false,false],manual:{},result:{mode:'selected',runs:'100'}};
      window.mount=initialState=>{
        window.workspace?.dispose();
        window.workspace=createSeasonSimulation({...context,initialState});
        document.querySelector('main').replaceChildren(workspace.element);
      };
      mount({stage,stageStates:[[stage.id,state]]});
      const {createLoadoutPackage}=await import('./application/contest-loadout-package.mjs');
      const data=createLoadoutPackage([{name:'测试',stage:{...stage,seasonNumber:53,stageNumber:1},loadout:{memories,manual:{}}}]);
      return {mapped:contestEngineMap.cards[key]??null,isolated:contestEngineMap.quarantinedCards?.[key]??null,data};
    }""", language)
    if scenario == 'quarantine':
        assert result['mapped'] is None and result['isolated']['reason'] == 'stamina_mismatch'
        assert result['isolated']['engineId'] == 801
    else:
        assert result['isolated'] is None and result['mapped'][0] == 801
        assert result['mapped'][1].startswith({'source': '82555657', 'deployed': '81d9a755'}[scenario])
    warning = page.locator('.season-loadout-body > .message')
    expect(warning).to_contain_text('頭上に注意！')
    expect(warning).to_contain_text('未强化版' if language == 'zh-CN' else '未強化版')
    assert '2' in warning.inner_text() and '4' in warning.inner_text()
    expect(page.locator('.season-simulate')).to_be_disabled()
    expect(page.locator('.season-loadout-save')).to_be_enabled()
    page.locator('.season-loadout-library-open').click()
    library = page.locator('#contest-loadout-library')
    library.locator('.loadout-library-tabs button').last.click()
    library.locator('#loadout-library-import-file').set_input_files({
        'name': 'synthetic.json', 'mimeType': 'application/json',
        'buffer': json.dumps(result['data']).encode(),
    })
    expect(library.locator('.loadout-library-import-preview li')).to_contain_text(warning.inner_text())
    library.locator('.dialog-head button').click()
    page.locator('#simulation-mode-recommended').click()
    expect(page.locator('.recommendation-description')).to_contain_text('頭上に注意！')
    expect(page.locator('.recommendation-start')).to_be_disabled()
    page.locator('#simulation-mode-optimization').click()
    expect(page.locator('.optimization-form').locator('..')).to_contain_text('頭上に注意！')
    page.locator('#simulation-mode-selected').click()
    page.evaluate('mount(workspace.captureState())')
    expect(warning).to_be_visible()
    page.locator('[data-customize-memory="0"]').click()
    page.locator('[data-memory-index="0"] [data-edit-card="1"]').click()
    dialog = page.locator('#contest-loadout-editor')
    expect(dialog.locator('.message')).to_contain_text('頭上に注意！')
    expect(dialog.locator('.primary')).to_be_disabled()
    assert dialog.evaluate('node=>node.scrollWidth<=node.clientWidth')
    dialog.locator('#contest-loadout-enhanced').press('Space')
    expect(dialog.locator('.message')).to_be_hidden()
    dialog.locator('.primary').click()
    expect(warning).to_be_hidden()
    expect(page.locator('.season-simulate')).to_be_enabled()
    assert not errors and not uploads, (errors, uploads)
    page.close()


if __name__ == '__main__':
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            for scenario in ('deployed', 'source', 'quarantine'):
                for viewport, locale in [(1440, 'zh-CN'), (390, 'ja')]:
                    check(chromium, viewport, locale, scenario)
                    print(scenario, viewport, locale, '通过')
        finally:
            chromium.close()
