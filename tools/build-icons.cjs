// Optional artwork build only. Requires Node and @resvg/resvg-js 2.6.2.
// The add-on, node and normal release builds use the checked-in binaries.
const fs = require('node:fs')
const path = require('node:path')
const { Resvg } = require('@resvg/resvg-js')
const root = path.resolve(__dirname, '..')
const art = path.join(root, 'Brand', 'icons')
const sizes = [16, 20, 24, 28, 32, 40, 48, 64, 128, 256]

// Windows DIBs are bottom-up with straight BGRA, followed by a padded AND mask.
function dib(image) {
  const n = image.width
  const maskStride = Math.ceil(n / 32) * 4
  const maskStart = 40 + n * n * 4
  const bytes = Buffer.alloc(maskStart + n * maskStride)
  bytes.writeUInt32LE(40, 0)
  bytes.writeUInt32LE(n, 4)
  bytes.writeUInt32LE(n * 2, 8)
  bytes.writeUInt16LE(1, 12)
  bytes.writeUInt16LE(32, 14)
  bytes.writeUInt32LE(n * n * 4, 20)
  const rgba = image.pixels
  for (let y = 0; y < n; ++y) {
    for (let x = 0; x < n; ++x) {
      const i = ((n - 1 - y) * n + x) * 4
      const dst = 40 + (y * n + x) * 4
      const a = rgba[i + 3]
      if (a === 0) {
        bytes[maskStart + y * maskStride + (x >> 3)] |= 128 >> (x % 8)
        continue
      }
      for (let c = 0; c < 3; ++c)
        bytes[dst + c] = Math.min(255, Math.round(rgba[i + 2 - c] * 255 / a))
      bytes[dst + 3] = a
    }
  }
  return bytes
}

for (const name of ['rendash', 'rendash-tray']) {
  const svg = fs.readFileSync(path.join(art, name + '.svg'))
  const render = value => new Resvg(svg, {
    font: { loadSystemFonts: false }, fitTo: { mode: 'width', value }
  }).render()
  const directory = Buffer.alloc(6 + sizes.length * 16)
  directory.writeUInt16LE(1, 2)
  directory.writeUInt16LE(sizes.length, 4)
  let offset = directory.length
  const frames = sizes.map((n, i) => {
    const image = render(n)
    const data = n === 256 ? image.asPng() : dib(image)
    const entry = 6 + i * 16
    directory[entry] = directory[entry + 1] = n % 256
    directory.writeUInt16LE(1, entry + 4)
    directory.writeUInt16LE(32, entry + 6)
    directory.writeUInt32LE(data.length, entry + 8)
    directory.writeUInt32LE(offset, entry + 12)
    offset += data.length
    return data
  })
  fs.writeFileSync(path.join(root, 'rendash_node', name + '.ico'), Buffer.concat([directory, ...frames]))
  fs.writeFileSync(path.join(art, name + '.png'), render(name === 'rendash' ? 1024 : 256).asPng())
  if (name === 'rendash-tray')
    fs.writeFileSync(path.join(root, 'addon', 'rendash', 'rendash-mark.png'), render(32).asPng())
}
