"""Paperless-ngx API handler for uploading, retrieving, and managing documents."""
import hashlib
from io import BytesIO
import logging
import mimetypes
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _task_payload(body):
    """Normalize a /api/tasks response (v9 dict/list or v10 paginated page) to a single task dict."""
    if isinstance(body, list):
        return body[0] if body else {}
    if isinstance(body, dict):
        results = body.get("results")
        if isinstance(results, list):
            return results[0] if results else {}
        return body
    return {}


class PaperlessHandler:
    """Handle interactions with the Paperless-ngx API using token-only auth."""

    def __init__(self, paperless_url: str, api_token: str):
        self.paperless_url = paperless_url.rstrip('/')
        self.base_url = self.paperless_url
        self.api_token = api_token
        self.session = requests.Session()
        self.session.headers.update(self._auth_headers())
        try:
            self.session.trust_env = False
        except Exception:
            pass

    def _auth_headers(self) -> Dict[str, str]:
        return {
            'Authorization': f'Token {self.api_token}',
            'User-Agent': 'Warracker-PaperlessIntegration/1.0',
            'Accept': 'application/json',
        }

    def _build_url(self, url_or_path: str) -> str:
        if url_or_path.startswith(('http://', 'https://')):
            return url_or_path
        return f"{self.paperless_url}/{url_or_path.lstrip('/')}"

    def _request(self, method: str, url_or_path: str, **kwargs) -> requests.Response:
        """Perform a token-authenticated request without cookies or redirect-following."""
        merged_headers = self._auth_headers()
        merged_headers.update(kwargs.pop('headers', None) or {})
        try:
            self.session.cookies.clear()
        except Exception:
            pass
        kwargs.setdefault('allow_redirects', False)

        response = self.session.request(method, self._build_url(url_or_path), headers=merged_headers, **kwargs)
        if 300 <= response.status_code < 400:
            location = response.headers.get('Location', '')
            logger.warning("Paperless request received unexpected redirect (HTTP %s) to %r", response.status_code, location)
            raise requests.exceptions.HTTPError(
                f"Unexpected redirect (HTTP {response.status_code}). Token auth likely rejected.",
                response=response,
            )
        return response

    def get(self, url_or_path: str, **kwargs) -> requests.Response:
        return self._request('GET', url_or_path, **kwargs)

    def test_connection(self) -> Tuple[bool, str]:
        """Test connectivity and token auth against the Paperless-ngx instance."""
        try:
            response = self.get('/api/documents/', params={'page_size': 1})
            response.raise_for_status()
            return True, "Connection successful"
        except requests.exceptions.ConnectionError:
            return False, "Cannot connect to Paperless-ngx instance. Check URL and network connectivity."
        except requests.exceptions.Timeout:
            return False, "Connection timeout. Paperless-ngx instance might be slow or unresponsive."
        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else 'unknown'
            if status_code == 401:
                return False, "Authentication failed. Check your API token."
            if status_code == 403:
                return False, "Access forbidden. Check your API token permissions."
            if isinstance(status_code, int) and 300 <= status_code < 400:
                return False, f"Unexpected redirect (HTTP {status_code}). Check your URL and API token."
            logger.warning("Paperless connection test HTTP error: %s", e)
            return False, f"HTTP error: {status_code}"
        except Exception as e:
            logger.error("Unexpected Paperless connection test error: %s", e)
            return False, "Unexpected error while testing Paperless-ngx connection."

    def find_document_by_checksum(self, checksum: str) -> Tuple[bool, Optional[int], str]:
        """Find an existing document by MD5 checksum in Paperless-ngx."""
        try:
            response = self.get(
                '/api/documents/',
                params={'checksum__iexact': checksum, 'ordering': '-created', 'page_size': 1},
                timeout=15,
            )
            response.raise_for_status()
            results = response.json().get('results') or []
            if results:
                doc_id = results[0].get('id')
                return True, doc_id, f"Found existing document: ID {doc_id}"
            return False, None, "No document found with matching checksum"
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error searching by checksum: {e}")
            return False, None, f"Search failed: HTTP {e.response.status_code}"
        except Exception as e:
            logger.error(f"Error searching by checksum: {e}")
            return False, None, f"Search failed: {e}"

    def _resolve_task_response(self, task_id: str, pending_msg: str) -> Tuple[bool, Optional[int], str]:
        resolved_id = self._get_document_id_from_task(task_id)
        if resolved_id:
            return True, resolved_id, "Document uploaded and processed successfully"
        logger.info("Upload accepted; processing asynchronously (task %s)", task_id)
        return True, None, pending_msg

    def upload_document(
        self,
        file_content: bytes,
        filename: str,
        title: Optional[str] = None,
        tags: Optional[list] = None,
        correspondent: Optional[str] = None,
    ) -> Tuple[bool, Optional[int], str]:
        """Upload a document to Paperless-ngx, returning (success, document_id, message)."""
        checksum = hashlib.md5(file_content).hexdigest()
        is_dup, existing_id, _ = self.find_document_by_checksum(checksum)
        if is_dup:
            return False, existing_id, "The file that is being uploaded to Paperless is a duplicate."

        try:
            mime_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
            files = {'document': (filename, BytesIO(file_content), mime_type)}
            data = {'title': title} if title else {}

            response = self._request('POST', '/api/documents/post_document/', files=files, data=data, timeout=60)
            response.raise_for_status()

            try:
                result = response.json()
            except Exception:
                text_body = response.text.strip().strip('"')
                if _UUID_RE.match(text_body):
                    return self._resolve_task_response(text_body, f"Document uploaded successfully: {text_body}")
                return True, None, "Document uploaded successfully"

            if isinstance(result, dict):
                if 'task_id' in result:
                    return self._resolve_task_response(
                        result['task_id'], "Document uploaded (processing asynchronously – link pending)"
                    )
                if 'id' in result:
                    return True, result['id'], "Document uploaded successfully"
                if result.get('success') or response.status_code == 200:
                    return True, None, "Document uploaded successfully"
                return True, None, "Document uploaded successfully (unknown JSON format)"

            if isinstance(result, str):
                id_match = re.search(r'"id"\s*:\s*(\d+)', result)
                if id_match:
                    return True, int(id_match.group(1)), f"Document uploaded successfully: {result}"
                if _UUID_RE.match(result.strip()):
                    return self._resolve_task_response(result.strip(), f"Document uploaded successfully: {result}")
                return True, None, f"Document uploaded successfully: {result}"

            return True, None, "Document uploaded successfully (unknown response type)"

        except requests.exceptions.Timeout:
            return False, None, "Upload timeout. The file might be too large or the connection is slow."
        except requests.exceptions.HTTPError as e:
            error_msg = f"Upload failed: HTTP {e.response.status_code}"
            try:
                detail = e.response.json()
                if isinstance(detail, dict) and 'detail' in detail:
                    error_msg += f" - {detail['detail']}"
                elif isinstance(detail, dict):
                    parts = [
                        f"{k}: {', '.join(v) if isinstance(v, list) else v}"
                        for k, v in detail.items()
                    ]
                    if parts:
                        error_msg += f" - {'; '.join(parts)}"
                else:
                    error_msg += f" - {detail}"
            except Exception:
                error_msg += f" - {e.response.reason}"
            return False, None, error_msg
        except Exception as e:
            logger.error(f"Error uploading document to Paperless-ngx: {e}")
            return False, None, f"Upload failed: {e}"

    def get_document_preview(self, document_id: int) -> Tuple[bool, Optional[bytes], str, Optional[str]]:
        """Get document preview/content from Paperless-ngx, falling back to download."""
        last_error = None
        for name, path in (
            ('preview', f'/api/documents/{document_id}/preview/'),
            ('download', f'/api/documents/{document_id}/download/'),
        ):
            try:
                response = self.get(path, timeout=30)
                response.raise_for_status()
                content_type = response.headers.get('Content-Type', 'application/octet-stream')
                return True, response.content, f"Document retrieved successfully via {name}", content_type
            except requests.exceptions.HTTPError as e:
                logger.warning(f"Failed to retrieve document {document_id} via {name}: HTTP {e.response.status_code}")
                last_error = e
                if e.response.status_code != 404:
                    return False, None, f"Failed to retrieve document: HTTP {e.response.status_code}", None
            except Exception as e:
                logger.warning(f"Error retrieving document {document_id} via {name}: {e}")
                last_error = e

        if isinstance(last_error, requests.exceptions.HTTPError) and last_error.response.status_code == 404:
            return False, None, "Document not found in Paperless-ngx", None
        return False, None, f"Retrieval failed: {last_error or 'All endpoints failed'}", None

    def debug_document_status(self, document_id: int) -> Dict[str, Any]:
        """Return diagnostic information for a Paperless-ngx document."""
        debug_info: Dict[str, Any] = {
            'document_id': document_id,
            'endpoints_tested': {},
            'document_exists': False,
            'document_info': None,
        }
        for name, path in (
            ('info', f'/api/documents/{document_id}/'),
            ('preview', f'/api/documents/{document_id}/preview/'),
            ('download', f'/api/documents/{document_id}/download/'),
            ('thumb', f'/api/documents/{document_id}/thumb/'),
        ):
            try:
                resp = self.get(path, timeout=15)
                debug_info['endpoints_tested'][name] = {
                    'status_code': resp.status_code,
                    'success': resp.status_code < 400,
                    'content_type': resp.headers.get('Content-Type', 'unknown'),
                    'content_length': len(resp.content) if resp.content else 0,
                }
                if name == 'info' and resp.status_code == 200:
                    debug_info['document_exists'] = True
                    try:
                        debug_info['document_info'] = resp.json()
                    except Exception:
                        debug_info['document_info'] = 'Could not parse JSON'
            except Exception as e:
                debug_info['endpoints_tested'][name] = {'error': str(e), 'success': False}

        try:
            resp = self.get('/api/documents/', params={'ordering': '-created', 'page_size': 10}, timeout=15)
            if resp.status_code == 200:
                recent = resp.json().get('results', [])
                debug_info['recent_documents'] = [
                    {'id': d.get('id'), 'title': d.get('title'), 'created': d.get('created')}
                    for d in recent
                ]
                debug_info['document_in_recent'] = any(d.get('id') == document_id for d in recent)
            else:
                debug_info['recent_documents'] = f'Error: {resp.status_code}'
        except Exception as e:
            debug_info['recent_documents'] = f'Exception: {e}'
        return debug_info

    def document_existence(self, document_id: int) -> str:
        """Return 'exists' (200), 'gone' (404), or 'unknown' (outage/other error) (PPL-04)."""
        try:
            response = self.get(f'/api/documents/{document_id}/', timeout=10)
            if response.status_code == 200:
                return 'exists'
            if response.status_code == 404:
                return 'gone'
            logger.warning(f"Paperless existence check for {document_id} returned HTTP {response.status_code}")
            return 'unknown'
        except Exception as e:
            logger.warning(f"Paperless existence check for {document_id} failed: {e}")
            return 'unknown'

    def document_exists(self, document_id: int) -> bool:
        """True only when Paperless affirmatively reports HTTP 200 for the document."""
        return self.document_existence(document_id) == 'exists'

    def find_document_by_title(self, title: str) -> Tuple[bool, Optional[int], str]:
        """Find the most recent document matching a title substring in Paperless-ngx."""
        try:
            response = self.get(
                '/api/documents/',
                params={'title__icontains': title, 'ordering': '-created', 'page_size': 10},
                timeout=15,
            )
            response.raise_for_status()
            results = response.json().get('results') or []
            if results:
                doc = results[0]
                return True, doc.get('id'), f"Found document: {doc.get('title', 'Unknown')}"
            return False, None, "Document not found"
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error searching for document: {e}")
            return False, None, f"Search failed: HTTP {e.response.status_code}"
        except Exception as e:
            logger.error(f"Error searching for document: {e}")
            return False, None, f"Search failed: {e}"

    def _get_document_id_from_task(
        self,
        task_id: str,
        timeout_secs: int = 600,
        poll_interval: float = 5.0,
    ) -> Optional[int]:
        """Poll /api/tasks until the upload task completes and yields a document ID."""
        if not task_id:
            return None

        task_url_primary = f"{self.paperless_url}/api/tasks/{task_id}/"
        task_url_legacy = f"{self.paperless_url}/api/tasks/"
        deadline = time.time() + timeout_secs
        use_list_endpoint = False

        while time.time() < deadline:
            try:
                if use_list_endpoint:
                    resp = self.get(task_url_legacy, params={"task_id": task_id}, timeout=10)
                else:
                    try:
                        resp = self.get(task_url_primary, timeout=10)
                        if resp.status_code == 404:
                            use_list_endpoint = True
                            resp = self.get(task_url_legacy, params={"task_id": task_id}, timeout=10)
                    except requests.exceptions.HTTPError as http_err:
                        if (
                            http_err.response.status_code == 404
                            and http_err.response.url.rstrip('/') == task_url_primary.rstrip('/')
                        ):
                            use_list_endpoint = True
                            resp = self.get(task_url_legacy, params={"task_id": task_id}, timeout=10)
                        else:
                            raise

                resp.raise_for_status()
                task_info = _task_payload(resp.json())
                state = task_info.get("state") or task_info.get("status")
                if isinstance(state, str):
                    state = state.upper()

                related_doc = task_info.get("related_document")
                if not related_doc:
                    related_ids = task_info.get("related_document_ids")
                    if isinstance(related_ids, list) and related_ids:
                        related_doc = related_ids[0]
                if not related_doc:
                    for field in ("result", "result_data"):
                        text = task_info.get(field)
                        if isinstance(text, str):
                            match = re.search(r"document id (\d+)", text)
                            if match:
                                related_doc = match.group(1)
                                break

                if state == "SUCCESS" and related_doc:
                    try:
                        return int(related_doc)
                    except (ValueError, TypeError):
                        logger.warning("Unexpected related_document value: %s", related_doc)
                        return None
                if state in {"FAILURE", "REVOKED"}:
                    logger.error("Paperless task %s finished with state %s", task_id, state)
                    return None

                time.sleep(poll_interval)
            except Exception as poll_err:
                logger.warning("Error polling task %s: %s", task_id, poll_err)
                time.sleep(poll_interval)

        logger.warning("Timed out after %s seconds waiting for Paperless task %s", timeout_secs, task_id)
        return None


_PAPERLESS_HANDLER_CACHE: Dict[Tuple[str, str], PaperlessHandler] = {}
_PAPERLESS_HANDLER_LOCK = threading.Lock()


def _get_cached_paperless_handler(paperless_url: str, paperless_token: str) -> PaperlessHandler:
    key = (paperless_url, paperless_token)
    with _PAPERLESS_HANDLER_LOCK:
        handler = _PAPERLESS_HANDLER_CACHE.get(key)
        if handler is None:
            if len(_PAPERLESS_HANDLER_CACHE) >= 4:
                for old in _PAPERLESS_HANDLER_CACHE.values():
                    try:
                        old.session.close()
                    except Exception:
                        pass
                _PAPERLESS_HANDLER_CACHE.clear()
            handler = PaperlessHandler(paperless_url, paperless_token)
            _PAPERLESS_HANDLER_CACHE[key] = handler
        return handler


def get_paperless_handler(conn) -> Optional[PaperlessHandler]:
    """Build or fetch a cached PaperlessHandler from site_settings, or None if disabled."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT key, value FROM site_settings "
                "WHERE key IN ('paperless_enabled', 'paperless_url', 'paperless_api_token')"
            )
            settings = dict(cur.fetchall())
        if settings.get('paperless_enabled', 'false').lower() != 'true':
            return None
        paperless_url = settings.get('paperless_url', '').strip()
        paperless_token = settings.get('paperless_api_token', '').strip()
        if not paperless_url or not paperless_token:
            logger.warning("Paperless-ngx is enabled but URL or API token is missing")
            return None
        return _get_cached_paperless_handler(paperless_url, paperless_token)
    except Exception as e:
        logger.error(f"Error creating Paperless handler: {e}")
        return None
