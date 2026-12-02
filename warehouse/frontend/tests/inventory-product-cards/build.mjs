import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { build } from 'vite';

const root = fileURLToPath(new URL('../../', import.meta.url));
const input = fileURLToPath(new URL('./index.html', import.meta.url));
const target = resolve(process.argv[2] ?? 'test-results/inventory-product-cards/carpot-inventory-preview.html');
const result = await build({
  root, configFile: false, envFile: false, plugins: [react()],
  build: {
    write: false,
    assetsInlineLimit: Number.MAX_SAFE_INTEGER,
    cssCodeSplit: false,
    rollupOptions: { input, output: { inlineDynamicImports: true } },
  },
});
const files = (Array.isArray(result) ? result : [result]).flatMap(entry => entry.output);
const html = files.find(file => file.type === 'asset' && file.fileName.endsWith('.html'));
const style = files.find(file => file.type === 'asset' && file.fileName.endsWith('.css'));
const modules = files.filter(file => file.type === 'chunk');
if (!html || !style || modules.length !== 1 || files.length !== 3) {
  throw new Error('Expected a single entry, stylesheet and module with all images embedded.');
}
const scriptTag = /<script[^>]+src="[^"]+".*?<\/script>/;
const stylesheetTag = /<link[^>]+rel="stylesheet"[^>]*>/;
if (!scriptTag.test(String(html.source)) || !stylesheetTag.test(String(html.source))) {
  throw new Error('The Vite entry HTML is missing the expected module or stylesheet.');
}
const script = modules[0].code.replace(/<\/script/gi, '<\\/script');
const standalone = String(html.source)
  .replace(scriptTag, () => `<script type="module">${script}</script>`)
  .replace(stylesheetTag, () => `<style>${style.source}</style>`);
await mkdir(dirname(target), { recursive: true });
await writeFile(target, standalone);
console.log(target);
