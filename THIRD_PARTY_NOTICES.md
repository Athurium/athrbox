# Third-party notices

AthuriumBox is MIT licensed (see [LICENSE](LICENSE)). It is built on, includes or adapts the work below.

## glassbox

- Source: [github.com/hakupao/glassbox](https://github.com/hakupao/glassbox), MIT License, Copyright (c) 2026 hakupao.
- What: AthuriumBox started from glassbox and much of its code is still glassbox's (the page, the exporter and publish gate, most
  of the hub and the tests). Its copyright line is kept in [LICENSE](LICENSE), whose MIT text covers it.
- glassbox in turn took the idea of one private dashboard plus a sanitized public snapshot from
  [iamcheyan/svc-dashboard](https://github.com/iamcheyan/svc-dashboard) (an idea, no code).

## ascii.rest

- Source: [github.com/bas3line/ascii](https://github.com/bas3line/ascii), MIT License, Copyright (c) 2026 bas3line.
- What: the algorithms of eleven pieces (jellyfish, aquarium, whale, starlings, fireflies, snowfall, sea-swell, pond-ripples,
  black-hole, moon-phases, lantern-lake) were rewritten for AthuriumBox's dot-matrix renderer as background templates 10-20.
  No source file was copied; each template names its source piece in a header comment, and the page caption credits ascii.rest
  on the days those templates are shown.
- Files: `web/art.js`, shipped in the page and in every public snapshot; the full license text is in its header and below.

```text
MIT License

Copyright (c) 2026 bas3line

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Phosphor Icons

- Source: Phosphor Icons, MIT License, Copyright (c) 2023 Phosphor Icons.
- Files: `web/icons.js` (icon paths; the full license text is in its header) and `web/vendor/LICENSE-phosphor.txt`.

## Public-domain data

- `web/art.js` embeds three public-domain maps, each named in the header comment of the piece that uses it:
  NASA's Black Marble 2012 night lights (NASA Earth Observatory / NOAA NGDC, Suomi NPP VIIRS) and the Natural Earth 1:50m land
  outline (piece 07), and the near side of the Clementine 750 nm lunar albedo mosaic (USGS; piece 19), each reduced to a coarse grid.
