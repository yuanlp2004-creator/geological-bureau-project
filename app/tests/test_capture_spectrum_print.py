"""The output must use the observed interval, even when the saved sample is a mean."""
from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.main import create_app
from backend.modules import spectrum_viewer
from backend.printing import PrintCancelled, SystemPrinters
from backend.runtime import Runtime
from tests.test_sample_turn_integration import finish_repeat, seed


def test_capture_interval_print_and_explicit_printer_selection(tmp_path, monkeypatch):
    database, method_id = seed(tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.acquisition_service()
    task = service.create_task({'method_id': method_id, 'method_version': 2, 'repeat_count': 1})
    sample = finish_repeat(service, task['id'])['samples'][0]
    index, band = next((i, b) for i, b in enumerate(sample['bands']) if b['storage_mode'] == 'averaged')
    turn, ccd = band['turn_index'], band['ccd_index']
    record = f"sample:{sample['id']}"
    url = f'/api/v1/spectra/{record}/print-pdf'
    options = {'ccd': index, 'mode': 'mean', 'visible_x_axis': 'point_index', 'visible_x_min': 100, 'visible_x_max': 151,
               'visible_y_min': 0, 'visible_y_max': 2000, 'capture_turn_index': turn,
               'exposure_start': 1, 'exposure_end': 1, 'print_layers': ['grayscale', 'curve']}
    rendered, queued = [], []
    original = spectrum_viewer.render_spectrum_pdf

    def render(curves, *args, **kwargs):
        rendered.append(curves[0]['points'])
        return original(curves, *args, **kwargs)

    def dispatch(path, name):
        if name == 'Cancel':
            raise PrintCancelled()
        queued.append((name, path, path.read_bytes()))

    monkeypatch.setattr(spectrum_viewer, 'render_spectrum_pdf', render)
    monkeypatch.setattr(SystemPrinters, 'printers', lambda self: [{'name': 'QA'}, {'name': 'Cancel'}])
    monkeypatch.setattr(SystemPrinters, 'dispatch_pdf', staticmethod(dispatch))
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post(url, json=options | {'printer_name': 'QA'}).status_code == 401
        credentials = {'username': 'operator', 'password': 'correct-horse'}
        client.post('/api/v1/auth/bootstrap', json=credentials).raise_for_status()
        token = client.post('/api/v1/auth/login', json=credentials).raise_for_status().json()['access_token']
        client.headers['Authorization'] = f'Bearer {token}'
        expected = client.get(f"/api/v1/acquisitions/tasks/{task['id']}/observation-band", params={
            'turn_index': turn, 'repeat_index': 0, 'ccd_index': ccd, 'start': 1, 'end': 1}).raise_for_status().json()
        pdf = client.post(url, json=options)
        assert pdf.is_success, pdf.text
        assert pdf.content.startswith(b'%PDF-') and pdf.headers['X-Visible-Point-Count'] == '52'
        assert [y for _, y in rendered[0]] == expected['points']
        assert client.post(url, json=options | {'capture_turn_index': 99, 'printer_name': 'QA'}).is_client_error
        assert client.post(url, json=options | {'printer_name': 'Missing'}).status_code == 422
        assert client.post(url, json=options | {'printer_name': 'Cancel'}).status_code == 409
        assert not queued
        assert client.post(url, json=options | {'printer_name': 'QA'}).status_code == 204
        assert len(queued) == 1 and queued[0][0] == 'QA' and queued[0][2].startswith(b'%PDF-')
        assert not queued[0][1].exists()
        with database.read() as db:
            outcomes = [row[0] for row in db.execute(
                "SELECT json_extract(details_json,'$.output') FROM audit_events WHERE action='spectrum.print' ORDER BY id")]
        assert outcomes == ['pdf', 'printer_not_found', 'cancelled', 'queued']
