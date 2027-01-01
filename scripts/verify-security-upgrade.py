"""Compare both legacy routes, exercise mobile menu and actual classifier in Chromium."""
import argparse, base64, functools, http.server, json, pathlib, threading, re
from playwright.sync_api import sync_playwright

SIZES = [(1920,1080),(1440,900),(390,844),(320,740)]
ROUTES = ['index.html','js1_project.html']
# 1x1 PNG generated as a local synthetic fixture. No user image leaves the browser.
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aGc0AAAAASUVORK5CYII=')

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*args): pass

def serve(root):
    server = http.server.ThreadingHTTPServer(('127.0.0.1',0), functools.partial(Quiet,directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://127.0.0.1:{server.server_port}/'

def snapshot(browser, base, route, size, root, label):
    w,h=size
    context=browser.new_context(viewport={'width':w,'height':h}, reduced_motion='reduce')
    page=context.new_page()
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    try:
        result=page.goto(base+route,wait_until='load',timeout=90000)
        assert result and result.ok
        page.wait_for_selector('#navPanel',state='attached')
        page.wait_for_function("!document.body.classList.contains('is-loading')")
        page.evaluate('document.fonts.ready')
        fingerprint=page.evaluate("""() => ({title:document.title, text:document.body.innerText,
            links:[...document.querySelectorAll('a[href]')].map(a=>a.getAttribute('href')),
            overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth),
            jquery:jQuery.fn.jquery})""")
        out=root/label
        out.mkdir(parents=True,exist_ok=True)
        page.screenshot(path=str(out/f'{route}-{w}.png'),full_page=True,animations='disabled')
        if w<=390:
            page.locator('.navPanelToggle').click()
            page.wait_for_selector('#navPanel.visible')
            page.screenshot(path=str(out/f'{route}-{w}-menu.png'),animations='disabled')
            page.locator('#navPanel .close').click()
            page.wait_for_function("!document.querySelector('#navPanel').classList.contains('visible')")
        fingerprint['menu_passed']=True
        if label=='after':
            assert fingerprint['jquery']=='3.7.1'
            if route=='js1_project.html':
                assert page.evaluate("tf.version.tfjs === '4.22.0' && typeof mobilenet.load === 'function'")
                assert page.evaluate("Array.from(document.querySelectorAll('script[src^=\"https://cdn.jsdelivr.net/\"]')).every(s=>s.integrity.startsWith('sha384-') && s.crossOrigin==='anonymous')")
                if w in (1440,390):
                    # Force CPU for reproducible headless inference, not a mock.
                    page.evaluate("async () => { await tf.setBackend('cpu'); await tf.ready(); }")
                    page.locator('#file').set_input_files({'name':'fixture.png','mimeType':'image/png','buffer':PNG})
                    page.wait_for_function("document.getElementById('img').complete && document.getElementById('img').naturalWidth>0 && !document.getElementById('modelrun').disabled")
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'Uploaded preview causes horizontal overflow'
                    page.locator('#modelrun').click()
                    page.wait_for_function("document.getElementById('throw').textContent.startsWith('The Predictions') || document.getElementById('throw').textContent.startsWith('Unable')",timeout=180000)
                    text=page.locator('#throw').inner_text()
                    assert text.startswith('The Predictions'),text
                    scores=re.findall(r' : ([0-9.eE+-]+)',text)
                    assert len(scores)==3 and all(0<=float(s)<=1 for s in scores),text
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'Inference results cause horizontal overflow'
                    fingerprint['real_inference']=True
                    fingerprint['inference_overflow']=page.evaluate('Math.max(0, document.documentElement.scrollWidth-innerWidth)')
                    page.screenshot(path=str(out/f'{route}-{w}-predictions.png'),full_page=True,animations='disabled')
                    page.get_by_role('button',name='Clear Screen').click()
                    page.wait_for_function("document.getElementById('modelrun').disabled && !document.getElementById('throw').textContent")
        fingerprint['errors']=errors
        return fingerprint
    finally:
        context.close()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--before',type=pathlib.Path,required=True)
    parser.add_argument('--after',type=pathlib.Path,required=True)
    parser.add_argument('--output',type=pathlib.Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    before,ub=serve(args.before); after,ua=serve(args.after)
    report={'comparisons':[], 'failures':[]}
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch()
            for route in ROUTES:
                for size in SIZES:
                    try:
                        a=snapshot(browser,ub,route,size,args.output,'before')
                        b=snapshot(browser,ua,route,size,args.output,'after')
                        for field in ('title','text','links'):
                            assert a[field]==b[field],f'Changed {field}'
                        assert b['overflow']<=a['overflow']+1,'Increased overflow'
                        assert not b['errors'], f"Candidate errors: {b['errors']}"
                        report['comparisons'].append({'route':route,'width':size[0],'baseline_overflow':a['overflow'],'candidate_overflow':b['overflow'],'menu_passed':b['menu_passed'],'real_inference':b.get('real_inference',False),'inference_overflow':b.get('inference_overflow'),'baseline_errors':a['errors']})
                    except Exception as e:
                        report['failures'].append({'route':route,'width':size[0],'error':str(e)})
            browser.close()
    finally:
        before.shutdown();after.shutdown()
        (args.output/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    if report['failures'] or len(report['comparisons'])!=8:
        raise SystemExit(1)

if __name__=='__main__': main()
