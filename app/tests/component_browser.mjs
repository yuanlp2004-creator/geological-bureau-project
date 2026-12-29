/** Mount a JSX entry relative to frontend/src in an isolated, network-free browser page. */
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const frontend = createRequire(new URL('../frontend/package.json', import.meta.url))
const { build } = createRequire(frontend.resolve('vite'))('esbuild')
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')

export async function withComponent(jsxSource, exercise, setup) {
  const bundle = await build({
    stdin: { contents: jsxSource, resolveDir: fileURLToPath(new URL('../frontend/src/', import.meta.url)), loader: 'tsx' },
    bundle: true, write: false, jsx: 'automatic', format: 'iife',
    define: { 'import.meta.env.DEV': 'false' },
  })
  const browser = await chromium.launch(process.env.PLAYWRIGHT_EXECUTABLE_PATH
    ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH }
    : { channel: process.platform === 'win32' ? 'msedge' : undefined })
  try {
    const page = await browser.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    page.setDefaultTimeout(5000)
    await page.route('**/*', route => route.request().url() === 'http://127.0.0.1/'
      ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><div id="root"></div>' })
      : route.abort())
    await setup?.(page)
    await page.goto('http://127.0.0.1/')
    for (const file of bundle.outputFiles) {
      if (file.path.endsWith('.css')) await page.addStyleTag({ content: file.text })
      else await page.addScriptTag({ content: file.text })
    }
    await exercise(page)
    assert.deepEqual(errors, [])
  } finally {
    await browser.close()
  }
}
