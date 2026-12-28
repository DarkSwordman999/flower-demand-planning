"""Render the JSON benchmark as a self-contained SVG (standard library only)."""
from pathlib import Path
import json
from statistics import median

root = Path(__file__).parent
report = json.loads((root / 'forecast_parallel.json').read_text(encoding='utf-8'))
rows = report['measurements']
mode_order = [('sequential', 'Последовательно', '#a8acb7'), ('threads', '4 потока', '#7aa2c8'), ('processes', '4 процесса / запуск', '#e9814e'), ('processes_warm', '4 процесса / прогреты', '#ed4050')]
parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="900" height="470" viewBox="0 0 900 470">', '<rect width="900" height="470" rx="16" fill="#10151c"/>', '<g font-family="Arial,sans-serif" fill="#f0f3f6">', '<text x="30" y="42" font-size="25" font-weight="bold">FloraPlan · прогнозирование спроса</text>', '<text x="30" y="68" font-size="13" fill="#adbac7">Tokyo wholesale, 120 наблюдений / ряд · медиана 3 прогонов · 4 рабочих процесса</text>']
for j, r in enumerate(rows):
    y0 = 112 + j*160
    parts += [f'<text x="30" y="{y0-12}" font-size="16" font-weight="bold">{r["series"]} рядов</text>', f'<text x="688" y="{y0-12}" font-size="12" fill="#adbac7">RSS, МиБ*</text>']
    for i, (key, label, color) in enumerate(mode_order):
        y = y0+i*30
        m = r['modes'][key]
        width = 410*m['median_s']/3.0
        parts += [f'<text x="30" y="{y+15}" font-size="13">{label}</text>', f'<rect x="220" y="{y}" width="410" height="21" rx="4" fill="#202833"/>', f'<rect x="220" y="{y}" width="{width:.2f}" height="21" rx="4" fill="{color}"/>', f'<text x="640" y="{y+15}" font-size="13">{m["median_s"]:.2f} с</text>',f'<text x="735" y="{y+15}" font-size="13">{median(m["peak_rss_mib"]):.0f}</text>']
parts += ['<text x="30" y="447" font-size="12" fill="#adbac7">* Суммарная RSS, общие страницы возможны повторно. Прогретые процессы: запуск исключён из времени.</text>', '</g></svg>']
(root / 'forecast_parallel.svg').write_text(''.join(parts)+'\n', encoding='utf-8')
