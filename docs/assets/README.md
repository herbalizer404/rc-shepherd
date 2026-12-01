# Visual assets

| File | Use |
| --- | --- |
| `demo.svg` | Animated terminal demo at the top of the README (CSS only, still for reduced motion). |
| `social-preview.png` | Repository link preview, 1280×640: GitHub → Settings → General → Social preview. |

Approved on 2026-12-01: social preview proposal A ("Terminal": dark, monospace name, `rc-shepherd status` with three running servers) and this demo. Proposals B (light typographic) and C (flock toward a phone) were not kept. Neither uses Anthropic's colors or logo, and both say "unofficial".

## Regenerate

```bash
python3 docs/assets/src/make_demo.py docs/assets/demo.svg
# social-preview.png: render docs/assets/src/social-preview.html at 1280×640 in a headless browser, e.g.
chromium --headless --hide-scrollbars --window-size=1280,640 \
  --screenshot=docs/assets/social-preview.png docs/assets/src/social-preview.html
```
