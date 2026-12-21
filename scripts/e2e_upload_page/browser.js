// Driven by driver.py: opens the upload page, drops three files, uploads.
const {chromium} = require('playwright');
const [page_url, bucket] = process.argv.slice(2);
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage();
  const errors = [];
  p.on('pageerror', e => errors.push(String(e)));
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await p.goto(page_url);
  await p.waitForSelector('.uppy-Dashboard-input', {state: 'attached'});
  await p.setInputFiles('.uppy-Dashboard-input >> nth=0', ['files/bon.pdf', 'files/photos.zip', 'files/huge.mov']);
  const info = await p.locator('.uppy-Informer').innerText().catch(() => '');
  console.log('INFORMER:', info.trim());
  await p.click('.uppy-StatusBar-actionBtn--upload');
  await p.waitForFunction(() => /Done\.|did not arrive/.test(document.getElementById('status').textContent), null, {timeout: 40000}).catch(async e => { console.log('TIMEOUT status=', await p.locator('#status').innerText(), 'bar=', await p.locator('.uppy-StatusBar').innerText().catch(()=>'')); await p.screenshot({path: 'page.png'}); console.log('ERRORS:', JSON.stringify(errors)); });
  console.log('STATUS:', await p.locator('#status').innerText());
  await p.screenshot({path: 'page.png'});
  console.log('ERRORS:', JSON.stringify(errors));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
