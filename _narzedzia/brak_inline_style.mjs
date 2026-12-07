// Bramka kolejki: odpowiednik `grep -rl 'style=' <katalog>`, ktory ma zwrocic pusto.
// Strony z CSP style-src 'self' nie moga miec stylow w atrybutach. Kod 1 i lista plikow, gdy cos znajdzie.
// Uzycie (w katalogu repozytorium, po zbudowaniu): node brak_inline_style.mjs [dist]
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'

const katalog = process.argv[2] || 'dist'
try {
  if (!statSync(katalog).isDirectory()) throw new Error('to nie katalog')
} catch (e) {
  console.error(`brak katalogu ${katalog}: ${e.message}`)
  process.exit(2)
}
const znalezione = readdirSync(katalog, { recursive: true })
  .map((f) => join(katalog, String(f)))
  .filter((f) => statSync(f).isFile() && readFileSync(f).includes('style='))
if (znalezione.length) {
  console.error(`style= w ${znalezione.length} plikach (CSP style-src 'self'):\n` + znalezione.join('\n'))
  process.exit(1)
}
console.log(`ok: brak style= w ${katalog}`)
