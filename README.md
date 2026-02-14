# Website Analyzer

Python CLI tool that analyzes a website URL for performance-related bottlenecks and generates a prioritized improvement plan.

## Features
- Fetches target page and follows redirects
- Estimates TTFB, HTML size, transfer weight, and request volume
- Samples linked assets (scripts, styles, images, media)
- Detects likely issues:
  - render-blocking scripts in `<head>`
  - oversized images
  - uncompressed text assets
  - weak static caching policies
  - slow resources
- Produces a heuristic performance score (0-100)
- Prints actionable improvement plan with priorities
- Optional JSON output for automation

## Setup
```bash
python -m venv .venv
. .venv/Scripts/activate
pip install -r requirements.txt
```

## Usage
```bash
python web_analyzer.py https://example.com
```

Optional flags:
```bash
python web_analyzer.py https://example.com --max-resources 60 --workers 15 --json-out report.json
```

## Notes
- Score is heuristic and based on sampled resources.
- For Core Web Vitals lab/field validation, pair this with Lighthouse and CrUX.
