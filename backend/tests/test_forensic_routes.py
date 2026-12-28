import asyncio
import io
import uuid
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from app.auth_service import get_current_perito
from app.database import get_db
from app.forensic_routes import router
from app.forensic_workflow import read_upload
from app.identity import require_identity
from app.storage.runtime import UploadSizeLimit


class ForensicRouteTests(TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.db = MagicMock()
        self.perito = SimpleNamespace(id=uuid.uuid4(), external_auth_id="external-test")
        self.user = {"id": "test", "email": "test@example.test", "status": "ACTIVO", "role": {"name": "PERITO"}}
        self.app.dependency_overrides[get_db] = lambda: self.db
        self.app.dependency_overrides[get_current_perito] = lambda: self.perito
        self.app.dependency_overrides[require_identity] = lambda: self.user
        self.client = TestClient(self.app)
        self.case_id = str(uuid.uuid4())

    def test_final_report_rejects_a_second_review_before_archiving(self):
        from app.models_db import AnalysisReport
        report = SimpleNamespace(expert_conclusions="Revisión ya guardada")
        query = MagicMock()
        query.filter.return_value.with_for_update.return_value.first.return_value = report
        self.db.query.side_effect = lambda model: query if model is AnalysisReport else MagicMock()
        with patch("app.forensic_routes.owned_case", return_value=SimpleNamespace(id=uuid.UUID(self.case_id))), patch("app.forensic_routes.get_storage") as storage:
            response = self.client.post(f"/api/v1/cases/{self.case_id}/reports/{uuid.uuid4()}/finalize", json={"expert_conclusions": "Otra revisión que no se debe admitir"})
            self.assertEqual(response.status_code, 409)
            storage.assert_not_called()
        query.filter.return_value.with_for_update.assert_called_once()

    def test_legacy_final_report_is_also_protected_by_its_sealed_result(self):
        from app.models_db import AnalysisReport
        report = SimpleNamespace(expert_conclusions=None)
        query = MagicMock()
        query.filter.return_value.with_for_update.return_value.first.return_value = report
        self.db.query.side_effect = lambda model: query if model is AnalysisReport else MagicMock()
        storage = MagicMock()
        storage.read.return_value = b'{"result": {"expert_conclusions": "Already reviewed"}}'
        with patch("app.forensic_routes.owned_case", return_value=SimpleNamespace(id=uuid.UUID(self.case_id))), patch("app.forensic_routes.get_storage", return_value=storage), patch("app.forensic_routes.descriptors", return_value=(MagicMock(), MagicMock())):
            response = self.client.post(f"/api/v1/cases/{self.case_id}/reports/{uuid.uuid4()}/finalize", json={"expert_conclusions": "No debe generar un segundo PDF final"})
            self.assertEqual(response.status_code, 409)
            storage.archive_report.assert_not_called()

    def test_final_report_is_archived_without_updating_the_append_only_row(self):
        from app.models_db import AnalysisReport, Evidence

        class AppendOnlyReport:
            id, expert_conclusions = uuid.uuid4(), None

            def __setattr__(self, name, value):
                raise AssertionError(f"analysis_reports no admite UPDATE: {name}")

        report = AppendOnlyReport()
        query = MagicMock()
        query.filter.return_value.with_for_update.return_value.first.return_value = report
        evidence = MagicMock()
        evidence.filter.return_value.first.return_value = SimpleNamespace(id=uuid.uuid4(), sha256_working_copy="0" * 64)
        self.db.query.side_effect = lambda model: {AnalysisReport: query, Evidence: evidence}.get(model, MagicMock())
        storage = MagicMock()
        storage.read.return_value = b'{"result": {"prediction": "Fake"}, "provenance": {}}'
        conclusions = "Se confirma la manipulación tras revisar la secuencia."
        archived = SimpleNamespace(id=uuid.uuid4(), kind="pdf", sha256="0" * 64, size_bytes=1, retention={"verified": True})
        with patch("app.forensic_routes.owned_case", return_value=SimpleNamespace(id=uuid.UUID(self.case_id))), \
                patch("app.forensic_routes.get_storage", return_value=storage), \
                patch("app.forensic_routes.descriptors", return_value=(MagicMock(), MagicMock())), \
                patch("app.forensic_routes.verified_working", return_value=(b"", MagicMock(), MagicMock())), \
                patch("app.forensic_routes.with_plates", return_value={}), \
                patch("app.forensic_routes.build_forensic_pdf", return_value=b"%PDF"), \
                patch("app.forensic_routes.add_bundle", return_value=[archived]), \
                patch("app.forensic_routes.record_audit_event", new_callable=AsyncMock) as recorded:
            response = self.client.post(f"/api/v1/cases/{self.case_id}/reports/{report.id}/finalize", json={"expert_conclusions": conclusions})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(storage.archive_report.call_args.args[0]["expert_conclusions"], conclusions)
        self.assertEqual(recorded.call_args.kwargs["action"], "EXPERT_REPORT_REVISION_ARCHIVED")

    def test_other_users_case_cannot_be_ingested_or_analyzed(self):
        self.db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.forensic_routes.get_storage") as storage:
            for endpoint in ["ingest", "analyze"]:
                result = self.client.post(f"/api/v1/cases/{self.case_id}/{endpoint}", files={"file": ("test.mp4", b"test", "video/mp4")})
                self.assertEqual(result.status_code, 404)
            storage.assert_not_called()

    def test_cross_case_artifact_download_is_rejected_before_decryption(self):
        self.db.query.return_value.filter.return_value.first.side_effect = [SimpleNamespace(id=uuid.UUID(self.case_id)), None]
        with patch("app.forensic_routes.get_storage") as storage:
            result = self.client.get(f"/api/v1/cases/{self.case_id}/artifacts/{uuid.uuid4()}/download")
            self.assertEqual(result.status_code, 404)
            storage.assert_not_called()

    def test_guests_cannot_ingest_download_or_use_legacy_predict(self):
        self.user["role"]["name"] = "INVITADO"
        with patch("app.forensic_routes.get_storage") as storage:
            self.assertEqual(self.client.post("/predict", files={"file": ("test.mp4", b"test", "video/mp4")}).status_code, 403)
            self.assertEqual(self.client.get(f"/api/v1/cases/{self.case_id}/artifacts").status_code, 403)
            storage.assert_not_called()

    def test_request_limit_is_enforced_before_multipart_processing(self):
        app = FastAPI()
        app.add_middleware(UploadSizeLimit, max_bytes=16)

        @app.post("/upload")
        async def endpoint():
            return {"ok": True}

        response = TestClient(app).post("/upload", content=b"X" * 17)
        self.assertEqual(response.status_code, 413)

    def test_empty_and_oversized_uploads_are_rejected(self):
        file = UploadFile(io.BytesIO(b""), filename="empty.mp4", headers=Headers({"content-type": "video/mp4"}))
        with self.assertRaises(HTTPException) as rejected:
            asyncio.run(read_upload(file))
        self.assertEqual(rejected.exception.status_code, 422)
        file = UploadFile(io.BytesIO(b"X" * 9), filename="big.mp4", headers=Headers({"content-type": "video/mp4"}))
        with patch("app.forensic_workflow.StorageConfig.from_env", return_value=SimpleNamespace(max_upload=8)):
            with self.assertRaises(HTTPException) as rejected:
                asyncio.run(read_upload(file))
        self.assertEqual(rejected.exception.status_code, 413)

    def test_untrusted_mime_does_not_reach_storage(self):
        file = UploadFile(io.BytesIO(b"<script>test</script>"), filename="evidence.html", headers=Headers({"content-type": "text/html"}))
        with self.assertRaises(HTTPException) as rejected:
            asyncio.run(read_upload(file))
        self.assertEqual(rejected.exception.status_code, 415)

    def test_photographs_are_rejected_before_being_preserved(self):
        self.db.query.return_value.filter.return_value.first.return_value = SimpleNamespace(id=uuid.UUID(self.case_id))
        with patch("app.forensic_routes.preserve") as preserve:
            for mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                response = self.client.post(f"/api/v1/cases/{self.case_id}/ingest", files={"file": ("foto.jpg", b"\xff\xd8\xff", mime)})
                self.assertEqual(response.status_code, 415, mime)
                self.assertIn("Solo se admiten videos", response.json()["detail"])
            preserve.assert_not_called()
