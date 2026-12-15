"""Shared HTTP result of a spectrum print or preview request."""

from fastapi import HTTPException, Response


def spectrum_print_response(output: str, content: bytes, headers: dict[str, str]) -> Response:
    if output == 'pdf':
        return Response(content, media_type='application/pdf', headers=headers)
    if output == 'queued':
        return Response(status_code=204)
    if output == 'cancelled':
        raise HTTPException(409, '已取消 Windows 打印')
    if output == 'printer_not_found':
        raise HTTPException(422, '选择的打印机已不可用，请重新选择')
    raise HTTPException(500, '未能提交打印，请检查打印机、纸型和打印队列')
