const fs = require('node:fs');
const path = require('node:path');
const output = '../engramvault/web/static/vendor';
fs.mkdirSync(output, { recursive: true });
for (const [source, destination] of [
    ['marked/lib/marked.umd.js', 'marked.min.js'],
    ['dompurify/dist/purify.min.js', 'purify.min.js'],
    ['marked/LICENSE', 'marked-LICENSE.txt'],
    ['dompurify/LICENSE', 'dompurify-LICENSE.txt'],
    ['dompurify/LICENSE-MPL', 'dompurify-LICENSE-MPL.txt'],
    ['tailwindcss/LICENSE', 'tailwind-LICENSE.txt'],
]) {
    fs.copyFileSync(path.join('node_modules', source), path.join(output, destination));
}
