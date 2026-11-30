#!/usr/bin/env python3
"""Render measured Code Graph benchmark JSON as a standalone SVG.

Usage: python scripts/render_benchmark.py result.json docs/assets/benchmark.svg
The input must come from scripts/benchmark.py; no timings are synthesized.
"""
import argparse
from html import escape
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

PHASES = (
    ('full_build_seconds', 'Initial full build', '#77aaff'),
    ('unchanged_build_seconds', 'Unchanged build', '#53e0c4'),
    ('incremental_build_seconds', 'Incremental rebuild', '#53e0c4'),
    ('forced_full_build_seconds', 'Forced full rebuild', '#77aaff'),
)


def validate(raw):
    if not isinstance(raw, dict):
        raise ValueError('Benchmark input must be a JSON object')
    result = dict(raw)
    for key, _, _ in PHASES:
        value = raw.get(key)
        if type(value) not in {int, float} or not math.isfinite(value) or value < 0:
            raise ValueError(f'{key} must be a finite nonnegative number')
    for key in ('files', 'incremental_parsed_files', 'incremental_reused_files', 'payload_bytes', 'max_bytes'):
        value = raw.get(key)
        minimum = 1 if key in {'files', 'max_bytes'} else 0
        if type(value) is not int or value < minimum:
            raise ValueError(f'{key} must be an integer greater than or equal to {minimum}')
    for key in ('python', 'platform'):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise ValueError(f'{key} must be a nonempty string')
    if type(raw.get('expected_symbol_found')) is not bool:
        raise ValueError('expected_symbol_found must be boolean')
    return result


def text(x, y, value, size=24, color='#edf5fc', weight=400, anchor='start'):
    return (f'<text x="{x}" y="{y}" fill="{color}" font-family="sans-serif" '
            f'font-size="{size}" font-weight="{weight}" text-anchor="{anchor}">'
            f'{escape(str(value))}</text>')


def rect(x, y, width, height, fill, stroke='none', radius=10):
    return (f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="{radius}" '
            f'fill="{fill}" stroke="{stroke}"/>')


def seconds(value):
    if value >= 10000:
        return f'{value:.3g} s'
    return f'{value:.3f} s'


def render(raw):
    data = validate(raw)
    maximum = max(data[key] for key, _, _ in PHASES)
    scale_maximum = maximum if maximum > 0 else 1
    plot_x, plot_width = 470, 870
    found = data['expected_symbol_found']
    budget_ok = data['payload_bytes'] <= data['max_bytes']
    headline = 'Measured builds. Bounded context.'
    subtitle = (f"{data['files']:,} source files · Python {data['python'][:40]} · "
                f"{data['platform'][:40]}")
    description = (
        f"Synthetic Code Graph benchmark on {data['platform']} with Python {data['python']} "
        f"and {data['files']} source files. "
        + ' '.join(f'{label}: {seconds(data[key])}.' for key, label, _ in PHASES)
        + f" Incremental build parsed {data['incremental_parsed_files']} files and reused "
        f"{data['incremental_reused_files']} files. Context payload: {data['payload_bytes']} bytes, "
        f"budget: {data['max_bytes']} bytes. Expected symbol found: {found}. "
        'Machine-specific timings; not an LLM accuracy benchmark.'
    )
    body = rect(1, 1, 1598, 848, '#0b1727', '#293e54', 24)
    body += text(64, 72, 'REPRODUCIBLE SYNTHETIC BENCHMARK', 18, '#53e0c4', 700)
    body += text(64, 137, headline, 48, weight=700)
    body += text(64, 184, subtitle, 24, '#a6b9cd')
    body += text(64, 250, 'BUILD PHASE', 17, '#a6b9cd', 700)
    body += text(plot_x, 250, 'WALL-CLOCK TIME / SECONDS', 17, '#a6b9cd', 700)
    for index, (key, label, color) in enumerate(PHASES):
        y = 285 + index * 78
        width = round(data[key] / scale_maximum * plot_width, 3)
        body += text(64, y + 30, label, 26, weight=600)
        body += rect(plot_x, y, plot_width, 42, '#13283d', radius=8)
        if width > 0:
            body += rect(plot_x, y, max(.8, width), 42, color, radius=min(8, width / 2))
        body += text(1498, y + 30, seconds(data[key]), 25, color, 600, 'end')
    body += text(plot_x, 625, '0', 18, '#a6b9cd')
    body += text(plot_x + plot_width, 625, seconds(scale_maximum), 18, '#a6b9cd', anchor='end')
    panels = (
        (64, 472, 'INCREMENTAL EXTRACTION',
         f"{data['incremental_parsed_files']:,} parsed / {data['incremental_reused_files']:,} reused", '#53e0c4'),
        (564, 472, 'CONTEXT PAYLOAD',
         f"{data['payload_bytes']:,} / {data['max_bytes']:,} bytes", '#53e0c4' if budget_ok else '#ffc77a'),
        (1064, 472, 'EXPECTED SYMBOL',
         'Found in returned context' if found else 'Not found in returned context', '#53e0c4' if found else '#ffc77a'),
    )
    for x, width, label, value, color in panels:
        body += rect(x, 662, width, 100, '#102236', '#2b455f', 14)
        body += text(x + 22, 694, label, 16, '#a6b9cd', 700)
        body += text(x + 22, 737, value, 24, color, 600)
    caption = 'Synthetic fixture · machine-specific timings · not an LLM accuracy benchmark'
    body += text(64, 813, caption, 22, '#a6b9cd')
    content = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="850" '
        'viewBox="0 0 1600 850" role="img" aria-labelledby="title desc">\n'
        f'<title id="title">Code Graph benchmark: {escape(headline)}</title>\n'
        f'<desc id="desc">{escape(description)}</desc>\n{body}\n</svg>\n'
    )
    ET.fromstring(content)
    return content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Measured JSON from scripts/benchmark.py')
    parser.add_argument('output', type=Path, help='Destination standalone SVG')
    args = parser.parse_args()
    try:
        content = render(json.loads(args.input.read_text(encoding='utf-8')))
        if args.input.resolve() == args.output.resolve():
            raise ValueError('Input JSON and output SVG must be different files')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content, encoding='utf-8')
    except (OSError, ValueError, OverflowError) as exc:
        parser.error(str(exc))
    print(f'Wrote {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
