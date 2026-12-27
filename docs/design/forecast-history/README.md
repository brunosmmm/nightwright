# Mockup: why a landing time moved, and how past forecasts did (IDEA-1879 / SPEC-0781)

Approved on 2026-12-27 through ESC-0107 and shipped by SPEC-0781. It is the real dashboard; cards,
queue rows and roadmap blocks are unchanged. `build.py` skips a patch the dashboard's files already
hold.

Two lines are added where a campaign's details are read:

```
Expected to land
04:10 to 05:00
Changed 02:14: sent back to build
Past forecasts: 7 of 8 in range, typically 12m off
```

- Home: in the `Expected to land` section of a card's hover and of a queued row's hover.
- Roadmap: in the side panel of a block, as `Expected to land: 04:10 to 05:00` followed by the two
  lines. They are plain text there: muted text is hard to read on the panel's inverted colors.

`Changed` is the last change only, with `MM-DD` before the time when it was on another day. With no
time, the change line shows under `No time yet: <why>` and the past line is left out. The past
figures are those of the campaign's project.

## Build

```
curl -s http://127.0.0.1:8791/api/snapshot > DATA_DIR/snapshot.json
curl -s http://127.0.0.1:8791/api/roadmap > DATA_DIR/roadmap.json
python3 docs/design/forecast-history/build.py DATA_DIR OUT.html
```

The change reasons and figures are the captured ones. Only when the capture has no change at all, or
no accuracy figures, `mock.js` adds sample ones. `build.py` patches the dashboard's own files and
adds captured data, which holds idea text, so neither the data nor the built page is committed.
The rest of the dashboard (run pages, ideas) is not in the mockup.
