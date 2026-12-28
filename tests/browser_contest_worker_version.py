"""合成旧页签与实际 Worker 映射错配，验证所有计算入口显示刷新提示。"""
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def check(page):
    errors = []
    page.on('pageerror', lambda error: errors.append(error.stack))

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        assert url.hostname == 'localhost' and request.method == 'GET' and not request.post_data
        if url.path == '/':
            return route.fulfill(content_type='text/html', body='<main></main><aside id="detail-dialog" hidden></aside>')
        path = (ROOT / url.path.lstrip('/')).resolve()
        if not path.is_relative_to(ROOT) or path.suffix not in ('.mjs', '.json'):
            return route.abort()
        route.fulfill(path=path)

    page.route('**/*', serve)
    page.goto('http://localhost/', wait_until='networkidle')
    page.evaluate("""async ()=>{
      const {features}=await import('./application/features.mjs');
      const {contestEngineMap}=await import('./domain/contest-engine-map.mjs');
      const {availabilityFixture}=await import('./tests/contest-card-availability-fixture.mjs');
      const {installMaster}=await import('./domain/catalog.mjs');
      const {createSeasonSimulation}=await import('./ui/season-simulation.mjs');
      const read=name=>fetch(`./tests/fixtures/public-data/${name}.json`).then(response=>response.json());
      const {communityRules}=await read('reference-data'),stage=(await read('contest-stage-capabilities')).stages[0];
      const {master,context}=availabilityFixture(communityRules,stage,4);
      installMaster(master);
      const {memories}=context,actual=contestEngineMap.source.effectsSha256;
      const state={stage,selected:memories,drafts:structuredClone(memories),editing:[false,false],manual:{},result:{mode:'selected',runs:'100'}};
      window.mount=()=>{
        window.workspace?.dispose();
        window.workspace=createSeasonSimulation({...context,initialState:{stage,stageStates:[[stage.id,state]]}});
        document.querySelector('main').replaceChildren(workspace.element);
      };
      window.setMismatch=enabled=>features.contestEffectsSha256=enabled?(actual[0]==='0'?'1':'0')+actual.slice(1):actual;
      setMismatch(true);mount();
    }""")
    message = '资料与模拟程序版本不一致，请刷新页面或使用配套的资料包。'
    page.locator('.season-simulate').click()
    expect(page.locator('.contest-simulation-output')).to_have_text(message)
    page.locator('#simulation-mode-recommended').click()
    page.locator('.recommendation-start').click()
    expect(page.locator('.recommendation-status')).to_have_text(message)
    page.locator('#simulation-mode-optimization').click()
    expect(page.locator('.optimization-configuration')).to_contain_text(message)
    expect(page.locator('.optimization-start')).to_be_disabled()
    expect(page.locator('.optimization-pool-retry')).to_be_hidden()
    # 先用匹配版本准备候选，再模拟延迟创建倍率和反推 Worker 时遇到部署切换。
    page.evaluate('setMismatch(false);mount()')
    page.locator('#simulation-mode-optimization').click()
    expect(page.locator('.optimization-fields')).to_be_enabled()
    page.evaluate('setMismatch(true)')
    page.locator('#optimization-attribute-vocal').fill('100')
    expect(page.locator('.optimization-multiplier-status span')).to_have_text(message)
    page.locator('.optimization-autofill').click()
    expect(page.locator('.optimization-autofill-notice')).to_have_text(message)
    assert not errors, errors


if __name__ == '__main__':
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            check(browser.new_page())
            print('延迟创建 Worker 的版本错配提示通过')
        finally:
            browser.close()
