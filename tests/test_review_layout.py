"""User scrolling must not move the song controls behind the flow navigation."""
import importlib.util
import json
from pathlib import Path
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'Playwright is required')
class ReviewLayoutTests(unittest.TestCase):
    def test_full_album_card_remains_scrollable_below_navigation(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except Exception as error:
                self.skipTest(str(error))
            try:
                page = browser.new_page(viewport={'width': 1280, 'height': 720})
                page.set_content('<header class="flow-header">流程导航</header><div class="app">'
                    '<aside class="sidebar"></aside><main class="main"><section id="view">'
                    '<div class="card" style="height:3000px">全场封面</div></section></main></div>')
                page.add_style_tag(content=(ROOT/'web/style.css').read_text())
                page.locator('.main').hover()
                page.mouse.wheel(0, 1200)
                page.wait_for_function("document.querySelector('.main').scrollTop > 0")
                self.assertGreaterEqual(page.locator('.card').evaluate('(el) => el.clientHeight'), 2990)
                self.assertEqual(page.evaluate('document.documentElement.scrollTop'), 0)
            finally:
                browser.close()

    def test_long_cover_review_keeps_both_navigation_rows_visible(self):
        from playwright.sync_api import sync_playwright, expect

        item = {'idx': 1, 'name': 'my_kink', 'title': 'My Kink Is Karma',
                'artist': 'Chappell Roan', 'kind': 'song'}
        concert = {'slug': 'sample', 'info': {'title': '2026 Lollapalooza', 'artist': 'Chappell Roan'},
                   'songs': [item], 'items': [item], 'has_cover_pool': False}
        song = {**item, 'concert': concert, 'portrait_review': {'covers': []},
                'bili_upload': json.dumps({'标题': item['title'], '简介': '演出简介。'*300})}
        covers = {'frames': [], 'variants': [], 'generated': [
            {'file': 'master.jpg', 'model': 'fibo', 'url': '/example.svg',
             'reference_url': '/example.svg', 'prompt': '构图说明\n'*1000}]}

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except Exception as error:
                self.skipTest(str(error))
            try:
                for width, height in ((1920, 1080), (1280, 720), (700, 500), (390, 844)):
                    with self.subTest(viewport=(width, height)):
                        context = browser.new_context(viewport={'width': width, 'height': height})
                        page = context.new_page()

                        def respond(route):
                            path = urlparse(route.request.url).path
                            if path == '/api/concerts':
                                route.fulfill(json=[{'slug': 'sample', 'title': 'Sample', 'tracks': [item]}])
                            elif path == '/api/concerts/sample':
                                route.fulfill(json=concert)
                            elif path.endswith('/cover_design'):
                                route.fulfill(json=covers)
                            elif path == '/api/concerts/sample/songs/my_kink':
                                route.fulfill(json=song)
                            elif path.startswith('/api/'):
                                route.fulfill(json={})
                            elif path == '/example.svg':
                                route.fulfill(content_type='image/svg+xml', body=(
                                    '<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080">'
                                    '<rect width="1920" height="1080" fill="#345"/></svg>'))
                            else:
                                file = ROOT/'web'/(path.lstrip('/') or 'index.html')
                                if file.is_file():
                                    route.fulfill(path=str(file))
                                else:
                                    route.abort()

                        page.route('**/*', respond)
                        page.goto('http://layout.test/#/sample/my_kink', wait_until='domcontentloaded')
                        tabs = page.get_by_role('tablist', name='单曲审核')
                        expect(tabs).to_be_visible()
                        tabs.get_by_role('tab', name='封面', exact=True).click()
                        expect(page.locator('.cover-review-table tbody tr')).to_have_count(1)
                        panel = page.locator('.song-review-card > section:visible')
                        panel.hover()
                        page.mouse.wheel(0, 1000)
                        page.wait_for_function('''() => document.querySelector(
                            '.song-review-card > section:not([hidden])').scrollTop > 0''')
                        geometry = page.evaluate('''() => ({
                            flow: document.querySelector('.flow-header').getBoundingClientRect().bottom,
                            controls: document.querySelector('.review-header').getBoundingClientRect().top,
                            scroll: document.documentElement.scrollTop,
                            overflow: document.body.scrollHeight-innerHeight
                        })''')
                        self.assertGreaterEqual(geometry['controls'], geometry['flow'])
                        self.assertEqual(geometry['scroll'], 0)
                        self.assertLessEqual(geometry['overflow'], 1)
                        expect(tabs.get_by_role('tab', name='投稿', exact=True)).to_be_visible()
                        page.get_by_role('tab', name='选品流', exact=True).click()
                        expect(page.locator('#app')).to_be_hidden()
                        page.get_by_role('tab', name='工作流', exact=True).click()
                        expect(tabs).to_be_visible()
                        context.close()
            finally:
                browser.close()

    def test_artist_singles_default_to_alphabetical_sort_independently_of_concerts(self):
        from playwright.sync_api import sync_playwright, expect

        concerts_index = [
            {'slug': 'concert_2025', 'title': '2025 Concert', 'artist': 'Zed', 'date': '2025-01-01',
             'tracks': [{'name': 'c1', 'title': 'Concert Song', 'published_at': '2025-01-01'}]},
            {'slug': 'artist_taylor_swift', 'title': 'Taylor Swift', 'artist': 'Taylor Swift', 'kind': 'artist',
             'tracks': [{'name': 't1', 'title': 'Fortnight', 'published_at': '2026-06-01'}]},
            {'slug': 'artist_bruno_mars', 'title': 'Bruno Mars', 'artist': 'Bruno Mars', 'kind': 'artist',
             'tracks': [{'name': 'b1', 'title': 'Grenade', 'published_at': '2024-01-01'}]},
            {'slug': 'artist_blackpink', 'title': 'BLACKPINK', 'artist': 'BLACKPINK', 'kind': 'artist',
             'tracks': [{'name': 'bp1', 'title': 'Pink Venom', 'published_at': '2025-01-01'}]},
            {'slug': 'artist_adele', 'title': 'Adele', 'artist': 'Adele', 'kind': 'artist',
             'tracks': [{'name': 'a1', 'title': 'Hello', 'published_at': '2015-10-23'}]},
        ]
        by_slug = {row['slug']: row for row in concerts_index}

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except Exception as error:
                self.skipTest(str(error))
            try:
                context = browser.new_context(viewport={'width': 1280, 'height': 720})
                context.add_init_script("localStorage.setItem('library-sort', 'published_at');")
                page = context.new_page()

                def respond(route):
                    path = urlparse(route.request.url).path
                    if path == '/api/concerts':
                        route.fulfill(json=concerts_index)
                    elif path.startswith('/api/concerts/') and '/songs/' in path:
                        parts = path.split('/')
                        slug, name = parts[3], parts[5]
                        group = by_slug[slug]
                        track = group['tracks'][0]
                        item = {'idx': 1, 'name': name, 'title': track['title'], 'artist': group['artist'], 'kind': 'song'}
                        concert = {'slug': slug, 'info': {'title': group['title'], 'artist': group['artist']},
                                   'songs': [item], 'items': [item], 'has_cover_pool': False}
                        route.fulfill(json={**item, 'concert': concert, 'portrait_review': {'covers': []}})
                    elif path.startswith('/api/concerts/'):
                        slug = path.split('/')[3]
                        group = by_slug[slug]
                        track = group['tracks'][0]
                        item = {'idx': 1, 'name': track['name'], 'title': track['title'], 'artist': group['artist'], 'kind': 'song'}
                        route.fulfill(json={'slug': slug, 'info': {'title': group['title'], 'artist': group['artist']},
                                            'songs': [item], 'items': [item], 'has_cover_pool': False})
                    elif path.startswith('/api/'):
                        route.fulfill(json={})
                    else:
                        file = ROOT/'web'/(path.lstrip('/') or 'index.html')
                        if file.is_file():
                            route.fulfill(path=str(file))
                        else:
                            route.abort()

                page.route('**/*', respond)
                page.goto('http://layout.test/#/concert_2025/c1', wait_until='domcontentloaded')
                sort_select = page.locator('#library-sort')
                expect(sort_select).to_have_value('published_at')
                self.assertEqual(sort_select.locator('option[value="default"]').text_content(), '默认顺序')

                page.get_by_role('tab', name='歌手单曲', exact=True).click()
                expect(sort_select).to_have_value('default')
                self.assertEqual(sort_select.locator('option[value="default"]').text_content(), '字母 A-Z')
                expect(page.locator('#concerts .group-link')).to_have_count(4)
                names = page.locator('#concerts .group-name').evaluate_all(
                    "els => els.map(el => el.firstChild.textContent.trim())")
                self.assertEqual(names, ['Adele', 'BLACKPINK', 'Bruno Mars', 'Taylor Swift'])
                self.assertTrue(page.url.endswith('#/artist_adele/a1') or '#/artist_adele' in page.url)

                sort_select.select_option('published_at')
                names_by_date = page.locator('#concerts .group-name').evaluate_all(
                    "els => els.map(el => el.firstChild.textContent.trim())")
                self.assertEqual(names_by_date, ['Taylor Swift', 'BLACKPINK', 'Bruno Mars', 'Adele'])

                sort_select.select_option('default')
                names_az = page.locator('#concerts .group-name').evaluate_all(
                    "els => els.map(el => el.firstChild.textContent.trim())")
                self.assertEqual(names_az, ['Adele', 'BLACKPINK', 'Bruno Mars', 'Taylor Swift'])
                context.close()
            finally:
                browser.close()


if __name__ == '__main__':
    unittest.main()
