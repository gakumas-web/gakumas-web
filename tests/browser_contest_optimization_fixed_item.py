"""校验不支持的专属道具不会因评级变更、切换角色或恢复草稿而消失。"""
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
      const {installMaster}=await import('./domain/catalog.mjs');
      const {createContestOptimization}=await import('./ui/contest-optimization.mjs');
      const {communityRules}=await (await fetch('./tests/fixtures/public-data/reference-data.json')).json();
      const planType='ProducePlanType_Plan1',ids=['hski','ttmr'];
      const idols=ids.map(id=>({id,characterId:id,name:id,planType,rarity:'IdolCardRarity_Ssr'}));
      const cards=ids.map(id=>({id,upgradeCount:0,name:id,rarity:'ProduceCardRarity_Ssr',definition:{originIdolCardId:id,planType}}));
      const items=ids.flatMap(id=>[id,id+'+'].map(name=>({id:name,name,definition:{originIdolCardId:id,planType,isExamEffect:true}})));
      const progression={tables:{
        IdolCard:ids.map(id=>({id,maxIdolCardLevelLimitRank:'IdolCardLevelLimitRank__7',idolCardPotentialId:'potential',beforeProduceItemId:id,afterProduceItemId:id+'+'})),
        IdolCardPotential:[{id:'potential',rank:'IdolCardPotentialRank__2',effectTypes:['Effect_InitialProduceItemChange']}],
      }};
      installMaster({communityRules,progression,idols:{cards:idols},tables:{ProduceCard:cards,ProduceItem:items,ProduceSkill:[],ProduceEffect:[],ProduceExamEffect:[],MemoryAbility:[]}});
      const context={stage:{planType},idolCards:ids.map(id=>({idolCardId:id,levelLimitRank:0,potentialRank:id==='hski'?2:0})),producerLevel:60,supportCards:[]};
      // 仅替换 Worker 回执：普通版可用，当前持有的强化版不支持。
      window.Worker=class {
        postMessage({mode,options}){
          if(mode!=='optimization-validate')throw new Error('意外启动计算');
          const keys=options.map(row=>row.key),blocked='item:hski+';
          if(!keys.includes(blocked)||!keys.includes('item:hski'))throw new Error('缺少测试道具');
          queueMicrotask(()=>this.onmessage({data:{type:'result',result:{supported:keys.filter(key=>key!==blocked),unsupported:[{key:blocked}]}}}));
        }
        terminate(){}
      };
      window.mount=form=>{
        window.panel?.dispose();
        window.panel=createContestOptimization({getContext:()=>context,initialState:{form}});
        document.querySelector('main').replaceChildren(panel.element);
        panel.refresh();
      };
      mount({characterId:'hski',items:['hski']});
    }""")
    start = page.locator('.optimization-start')
    grade = page.locator('[data-optimization-grade="0"]')

    def blocked():
        expect(grade).to_be_enabled()
        assert page.evaluate('panel.captureDraft().items[0]') == 'hski+'
        expect(page.locator('[data-optimization-item="0"]')).to_be_visible()
        expect(page.locator('.optimization-configuration')).to_contain_text('固定配置不支持：hski+')
        expect(start).to_be_disabled()

    blocked()
    grade.select_option('13' if grade.input_value() != '13' else '15')
    blocked()
    page.locator('[data-character-id="ttmr"]').click()
    assert page.evaluate('panel.captureDraft().items[0]') == 'ttmr'
    expect(start).to_be_enabled()
    page.locator('[data-character-id="hski"]').click()
    blocked()
    page.evaluate('mount(panel.captureDraft())')
    blocked()
    assert not errors, errors


if __name__ == '__main__':
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            check(browser.new_page())
            print('固定专属道具回归通过')
        finally:
            browser.close()
