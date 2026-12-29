"""不可变曲线快照的预览、PDF 和打印记录。"""

from __future__ import annotations

import hashlib
import html
import io
import math
from typing import Any
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from ...db import Database, utc_now
from .errors import AnalysisError
from .serialization import _json
from .repository import AnalysisRepository


_CURVE_FONT = "GeoSpectrum-Curve-CJK"

_CURVE_FONT_READY = False


def _curve_font() -> str:
    global _CURVE_FONT_READY
    if _CURVE_FONT_READY:
        return _CURVE_FONT
    for path in (
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        try:
            pdfmetrics.registerFont(TTFont(_CURVE_FONT, path))
            _CURVE_FONT_READY = True
            return _CURVE_FONT
        except (OSError, ValueError):
            continue
    return "Helvetica"


class CurvePrintingService:
    def __init__(self, database: Database, repository: AnalysisRepository):
        self.database = database
        self.repository = repository

    def _curve_model(self, db, row) -> dict[str, Any]:
        curve = self.repository._curve_row(row)
        run = db.execute("SELECT method_version_id FROM analysis_runs WHERE id=?", (row["run_id"],)).fetchone()
        snapshot = self.repository.methods.bind_snapshots(db).by_id(run[0])
        line = next((item for item in snapshot.payload.get("lines", [])
                     if str(item.get("id")) == str(row["line_id"])), {}) if snapshot else {}
        curve["unit"] = line.get("unit", "")
        if line.get("element") and isinstance(line.get("wavelength_nm"), (int, float)):
            curve["line_label"] = f"{line['element']} {line['wavelength_nm']:.4f} nm"
        return curve

    @staticmethod
    def _curve_title(curve: dict[str, Any]) -> str:
        fit = {"linear": "直线拟合", "quadratic": "二次曲线", "cubic": "三次曲线", "spline": "样条函数"}
        axes = {"normal": "普通坐标", "logarithmic": "对数坐标"}
        return " · ".join((curve.get("line_label") or "标准曲线",
                           fit.get(curve["fit_mode"], curve["fit_mode"]),
                           axes.get(curve["coordinate_type"], curve["coordinate_type"])))

    @staticmethod
    def _fit_summary(curve: dict[str, Any], mode: str) -> str:
        points = curve["diagnostics"]["points"]
        active = sum(bool(point.get("active", True)) for point in points)
        inactive = sum(not point.get("active", True) for point in curve.get("points", points))
        summary = f"参与拟合 {active} · 停用 {inactive}"
        if active < len(points):
            summary += " · 空心点未参与拟合" if mode == "image" else " · 停用点仅供诊断"
        return summary

    @staticmethod
    def _curve_preview_html(curve: dict[str, Any], mode: str) -> str:
        title = f"{CurvePrintingService._curve_title(curve)} · 分析值 ({curve.get('unit', '')})"
        diagnostics = curve["diagnostics"]
        if mode == "text":
            rows = "".join(
                (
                    f"<tr><td>{int(item['point_index']) + 1}</td><td>{html.escape(str(item['name']))}</td><td>"
                    f"{'—' if item['original_intensity'] is None else format(item['original_intensity'], '.8g')}</td><td>{float(item['adjusted_intensity']):.8g}"
                    f"</td><td>{float(item['standard_value']):.8g}</td><td>{float(item['calculated_value']):.8g}"
                    f"</td><td>{float(item['residual']):.5g}</td><td>"
                    f"{'—' if item.get('relative_error_percent') is None else format(float(item['relative_error_percent']), '.5g')}</td>"
                    f"<td>{'参与' if item.get('active', True) else '未参与'}</td></tr>"
                )
                for item in diagnostics["points"]
            )
            content = (
                f"<table><thead><tr><th>#</th><th>标准点</th><th>原始强度</th><th>修正强度</th><th>标准值</th><th>计算值</th>"
                f"<th>残差</th><th>相对误差 %</th><th>拟合</th></tr></thead><tbody>{rows}</tbody></table>"
            )
        else:
            chart = curve["chart"]
            points = diagnostics["points"]
            transform = lambda value: math.log(max(float(value),1e-300)) if curve['coordinate_type'] == 'logarithmic' else float(value)
            all_x = [transform(item['value']) for item in chart] + [transform(item['standard_value']) for item in points]
            all_y = [transform(item['intensity']) for item in chart] + [transform(item['adjusted_intensity']) for item in points]
            min_x, max_x = min(all_x), max(all_x)
            min_y, max_y = min(all_y), max(all_y)
            span_x, span_y = max(max_x - min_x, 1e-12), max(max_y - min_y, 1e-12)
            polyline = " ".join(
                (
                    f"{40 + 820 * (transform(item['value']) - min_x) / span_x:.2f},"
                    f"{300 - 260 * (transform(item['intensity']) - min_y) / span_y:.2f}"
                )
                for item in chart
            )
            circles = "".join(
                (
                    f"<circle cx='{40 + 820 * (transform(item['standard_value']) - min_x) / span_x:.2f}' "
                    f"cy='{300 - 260 * (transform(item['adjusted_intensity']) - min_y) / span_y:.2f}' "
                    f"class='{'active' if item.get('active', True) else 'inactive'}' r='5'/>"
                )
                for item in points
            )
            content = (
                f"<svg viewBox='0 0 900 340' role='img' aria-label='标准曲线'><rect x='40' y='40' width='820' "
                f"height='260'/><polyline points='{polyline}'/>{circles}<text x='400' y='335'>分析值 ({html.escape(curve.get('unit',''))})</text><text x='4' y='25'>强度</text></svg>"
            )
        return (
            f"""<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>{html.escape(title)}"""
            f"""</title><style>@page{{size:A4 landscape;margin:14mm}}*{{box-sizing:border-box}}"""
            f"""body{{font-family:'Microsoft YaHei',sans-serif;color:#263d4d;margin:22px}}"""
            f"""header{{border-bottom:2px solid #2b7d87;margin-bottom:18px;padding-bottom:10px}}"""
            f"""h1{{font-size:22px;margin:0 0 5px}}small{{color:#71818d}}table{{width:100%;"""
            f"""border-collapse:collapse}}th,td{{border-bottom:1px solid #dfe7eb;padding:8px;"""
            f"""text-align:right}}th:nth-child(2),td:nth-child(2){{text-align:left}}svg{{width:100%;"""
            f"""height:auto;background:#f8fafb}}svg rect{{fill:#fff;stroke:#9fb2bd}}polyline{{fill:none;"""
            f"""stroke:#267d88;stroke-width:2.4}}circle{{fill:#ed8c4a;stroke:#fff;stroke-width:2}}"""
            f"""circle.inactive{{fill:none;stroke:#576776}}"""
            f"""footer{{margin-top:14px;color:#768590}}@media print{{body{{margin:0}}}}</style></head>"""
            f"""<body><header><h1>{html.escape(title)}</h1><small>曲线快照 #{curve["id"]} · """
            f"""{CurvePrintingService._fit_summary(curve, mode)}</small>"""
            f"""</header>{content}<footer>相关系数 """
            f"""{diagnostics.get("correlation") if diagnostics.get("correlation") is not None else "—"} · """
            f"""RMSE {diagnostics["rmse"]:.8g}</footer></body></html>"""
        )

    def _curve_pdf(self, curve: dict[str, Any], mode: str) -> bytes:
        font = _curve_font()
        output = io.BytesIO()
        width, height = landscape(A4)
        pdf = canvas.Canvas(output, pagesize=(width, height), pageCompression=1, invariant=1)
        pdf.setTitle(f"GeoSpectrum 标准曲线 {self._curve_title(curve)}")
        pdf.setFont(font, 16)
        pdf.setFillColor(colors.HexColor("#245f69"))
        pdf.drawString(18 * mm, height - 18 * mm, "GeoSpectrum 标准曲线")
        pdf.setFont(font, 9)
        pdf.setFillColor(colors.HexColor("#637986"))
        pdf.drawString(
            18 * mm,
            height - 25 * mm,
            f"{self._curve_title(curve)}  ·  快照 #{curve['id']}  ·  分析值 ({curve.get('unit', '')})",
        )
        pdf.drawString(18 * mm, height - 31 * mm, self._fit_summary(curve, mode)
                       + f" · RMSE {curve['diagnostics']['rmse']:.8g}")
        if mode == "text":
            y = height - 38 * mm
            headers = ("#", "标准点", "原始强度", "修正强度", "标准值", "计算值", "残差", "相对误差 %", "拟合")
            xs = (12, 23, 56, 91, 126, 161, 196, 235, 270)
            pdf.setFont(font, 8.5)
            pdf.setFillColor(colors.HexColor("#405969"))
            for x, label in zip(xs, headers, strict=True):
                pdf.drawString(x * mm, y, label)
            y -= 6 * mm
            for item in curve["diagnostics"]["points"]:
                if y < 16 * mm:
                    pdf.showPage(); pdf.setFont(font, 8.5); y = height - 20 * mm
                    for x, label in zip(xs, headers, strict=True): pdf.drawString(x * mm, y, label)
                    y -= 6 * mm
                values = (
                    str(int(item["point_index"]) + 1),
                    str(item["name"]),
                    '—' if item['original_intensity'] is None else f"{item['original_intensity']:.8g}",
                    f"{item['adjusted_intensity']:.8g}",
                    f"{item['standard_value']:.8g}",
                    f"{item['calculated_value']:.8g}",
                    f"{item['residual']:.5g}",
                    '—' if item.get('relative_error_percent') is None else f"{item['relative_error_percent']:.5g}",
                    "参与" if item.get("active", True) else "未参与",
                )
                for x, value in zip(xs, values, strict=True):
                    pdf.drawString(x * mm, y, value)
                y -= 6 * mm
        else:
            chart, points = curve["chart"], curve["diagnostics"]["points"]
            transform = lambda value: math.log(max(float(value),1e-300)) if curve['coordinate_type'] == 'logarithmic' else float(value)
            all_x = [transform(item['value']) for item in chart] + [transform(item['standard_value']) for item in points]
            all_y = [transform(item['intensity']) for item in chart] + [transform(item['adjusted_intensity']) for item in points]
            min_x, max_x, min_y, max_y = min(all_x), max(all_x), min(all_y), max(all_y)
            span_x, span_y = max(max_x - min_x, 1e-12), max(max_y - min_y, 1e-12)
            left, bottom, plot_width, plot_height = 24 * mm, 27 * mm, width - 44 * mm, height - 70 * mm
            pdf.setStrokeColor(colors.HexColor("#cad6dc"))
            pdf.rect(left, bottom, plot_width, plot_height)
            pdf.setFont(font,9)
            pdf.drawString(left+plot_width/2,bottom-8*mm,f"分析值 ({curve.get('unit','')})")
            pdf.drawString(left,bottom+plot_height+3*mm,'强度')
            path = pdf.beginPath()
            for index, item in enumerate(chart):
                x = left + (transform(item['value']) - min_x) / span_x * plot_width
                y = bottom + (transform(item['intensity']) - min_y) / span_y * plot_height
                path.moveTo(x, y) if index == 0 else path.lineTo(x, y)
            pdf.setStrokeColor(colors.HexColor("#267d88"))
            pdf.setLineWidth(1.4)
            pdf.drawPath(path, stroke=1)
            pdf.setFillColor(colors.HexColor("#ed8c4a"))
            pdf.setStrokeColor(colors.HexColor("#576776"))
            for item in points:
                x = left + (transform(item['standard_value']) - min_x) / span_x * plot_width
                y = bottom + (transform(item['adjusted_intensity']) - min_y) / span_y * plot_height
                active = item.get("active", True)
                pdf.circle(x, y, 2.2, stroke=int(not active), fill=int(active))
        pdf.showPage()
        pdf.save()
        return output.getvalue()

    def curve_preview(self, run_id: int, curve_snapshot_id: int, mode: str, actor_user_id: int | None = None) -> str:
        if mode not in {"image", "text"}:
            raise AnalysisError("analysis_curve_print_mode_invalid", "打印模式必须是 image 或 text", status_code=422)
        with self.database.write() as db:
            row = db.execute(
                "SELECT * FROM analysis_curve_snapshots WHERE id=? AND run_id=?", (curve_snapshot_id, run_id)
            ).fetchone()
            if row is None:
                raise AnalysisError("analysis_curve_snapshot_not_found", "曲线快照不存在", status_code=404)
            curve = self._curve_model(db, row)
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.curve.preview",
                run_id,
                {"curve_snapshot_id": curve_snapshot_id, "mode": mode, "result_sha256": row["result_sha256"]},
            )
        return self._curve_preview_html(curve, mode)

    def print_curve(
        self, run_id: int, curve_snapshot_id: int, mode: str, actor_user_id: int | None = None
    ) -> tuple[bytes, dict[str, Any]]:
        if mode not in {"image", "text"}:
            raise AnalysisError("analysis_curve_print_mode_invalid", "打印模式必须是 image 或 text", status_code=422)
        with self.database.write() as db:
            row = db.execute(
                "SELECT * FROM analysis_curve_snapshots WHERE id=? AND run_id=?", (curve_snapshot_id, run_id)
            ).fetchone()
            if row is None:
                raise AnalysisError("analysis_curve_snapshot_not_found", "曲线快照不存在", status_code=404)
            content = self._curve_pdf(self._curve_model(db, row), mode)
            digest = hashlib.sha256(content).hexdigest()
            cursor = db.execute(
                (
                    "INSERT INTO analysis_curve_print_jobs(run_id, curve_snapshot_id, mode, "
                    "request_json, content_blob, content_sha256, byte_length, actor_user_id, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    run_id,
                    curve_snapshot_id,
                    mode,
                    _json({"mode": mode, "curve_result_sha256": row["result_sha256"]}),
                    content,
                    digest,
                    len(content),
                    self.repository._actor(db, actor_user_id),
                    utc_now(),
                ),
            )
            job_id = int(cursor.lastrowid)
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.curve.print",
                run_id,
                {
                    "print_job_id": job_id,
                    "curve_snapshot_id": curve_snapshot_id,
                    "mode": mode,
                    "content_sha256": digest,
                    "byte_length": len(content),
                },
            )
        return content, {"job_id": job_id, "sha256": digest, "byte_length": len(content)}
