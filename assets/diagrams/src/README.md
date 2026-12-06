# Diagram sources

Every diagram and chart in the main README is drawn here, in code, in a hand-drawn style:
[rough.js](https://roughjs.com) 4.6.6 and the Kalam font (Google Fonts, SIL Open Font License).
Chart numbers are copied from saved result files; each chart names its source.

| File | Draws |
|---|---|
| `lib.js` | helpers: `diagram`, `box`, `diamond`, `frame`, `arrow`, `table`, `hbar`, `legend`, colour palette |
| `diagrams.js` | `overview`, `database`, `splits` |
| `stages.js` | `stage1-data`, `stage2-predictor`, `stage3-request`, `stage4-advisor`, `stage5-collector`, `deploy` |
| `charts.js` | `chart-qerror`, `chart-models`, `chart-advisor`, `chart-collector` |

```
npm install                      # roughjs (node_modules is git-ignored)
curl -sfLO https://github.com/google/fonts/raw/main/ofl/kalam/Kalam-Regular.ttf
curl -sfLO https://github.com/google/fonts/raw/main/ofl/kalam/Kalam-Bold.ttf
python render.py .. 1.5          # every <svg id> → ../<id>.png (needs playwright + chromium)
```

`render.py` prints `TOO WIDE: ...` for any box text wider than its box.
