// Driven by driver.py: opens the upload page, drops three files, uploads.
const {chromium} = require('playwright');
const [page_url] = process.argv.slice(2);
(async () => {
  const opts = {};
  if (process.env.CHROMIUM) opts.executablePath = process.env.CHROMIUM;
  opts.args = ['--no-sandbox'];
  const b = await chromium.launch(opts);
  const p = await b.newPage();
  const errors = [];
  let parts = 0;
  p.on('pageerror', e => errors.push(String(e)));
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  p.on('response', r => { if (r.status() >= 400) console.log('HTTP', r.status(), r.request().method(), r.url().split('?')[0]); });
  p.on('request', q => { if (q.method() === 'PUT' && /[?&]partNumber=/.test(q.url())) parts += 1; });
  // The browser asks for a favicon nobody serves; that 404 is not the page's.
  await p.route('**/favicon.ico', r => r.fulfill({status: 204, body: ''}));
  await p.goto(page_url);
  await p.waitForSelector('.uppy-Dashboard-input', {state: 'attached'});
  await p.setInputFiles('.uppy-Dashboard-input >> nth=0', ['files/bon.pdf', 'files/photos.zip', 'files/huge.mov']);
  const info = await p.locator('.uppy-Informer').innerText().catch(() => '');
  console.log('INFORMER:', info.trim());
  await p.click('.uppy-StatusBar-actionBtn--upload');
  await p.waitForFunction(() => /Done\.|did not arrive/.test(document.getElementById('status').textContent), null, {timeout: 60000}).catch(async () => { console.log('TIMEOUT bar=', await p.locator('.uppy-StatusBar').innerText().catch(() => '')); });
  console.log('STATUS:', await p.locator('#status').innerText());
  console.log('PARTS:', parts);
  await p.screenshot({path: 'page.png', fullPage: true});
  console.log('SCREENSHOT:', process.cwd() + '/page.png');
  console.log('ERRORS:', JSON.stringify(errors));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
