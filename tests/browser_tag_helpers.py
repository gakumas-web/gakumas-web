"""浏览器回归共用的目录就绪等待与行内标签编辑助手。"""
import re

from playwright.sync_api import expect


def wait_catalog(page, scope):
    # 主资料首次载入本来就需要刷新页面；测量标签时先排除这项独立更新。
    page.wait_for_function('''async scope => {
      const {loadingMetrics}=await import('./application/loading-metrics.mjs');
      return loadingMetrics().runs.findLast(run=>run.name==='view'&&run.view===scope)?.outcome==='ready';
    }''', arg=scope)
    if scope == 'memories':
        expect(page.locator('#inheritance-skill-open')).to_be_enabled(timeout=60000)
    page.evaluate('''() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))''')


def open_editor(container):
    container.locator('.edit-custom-tags').click()
    expect(container.locator('.edit-custom-tags')).to_have_attribute('aria-expanded', 'true')
    editor = container.locator('.inline-tag-editor')
    expect(editor).to_be_visible()
    return editor


def close_editor(page, container):
    page.keyboard.press('Escape')
    expect(container.locator('.inline-tag-editor')).not_to_be_visible()
    expect(container.locator('.edit-custom-tags')).to_have_attribute('aria-expanded', 'false')
    expect(container.locator('.edit-custom-tags')).to_be_focused()


def toggle_tag(editor, name, assigned=True):
    option = editor.get_by_role('button', name=name, exact=True)
    expect(option).to_have_class(re.compile(r'\binline-tag-option\b'))
    option.click()
    expect(option).to_have_attribute('aria-pressed', str(assigned).lower())
