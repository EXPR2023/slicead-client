import base64
import http.client
import json
import os
import random
import re
import ssl
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class LlmClient:
	"""轻量 HTTP 客户端，兼容多家聊天/多模态接口。"""

	def __init__(self, monitor_event_callback=None):
		self._monitor_event_callback = monitor_event_callback if callable(monitor_event_callback) else None
		self._last_openai_assistant_message = None
		# Lazy-init proxy opener; shared across requests to avoid repeated setup.
		self._proxy_opener: urllib.request.OpenerDirector | None = None

	def set_monitor_event_callback(self, callback):
		self._monitor_event_callback = callback if callable(callback) else None

	# ── Provider Adapter 公共接口 ──

	def post_json(self, url, payload, headers, timeout_seconds=None, max_attempts=None):
		"""HTTP POST JSON。供 ProviderRouter 调用。"""
		return self._post_json(url, payload, headers,
							   timeout_seconds=timeout_seconds,
							   max_attempts=max_attempts)

	def stream_sse(self, url, payload, headers, timeout_seconds=None):
		"""流式 SSE 请求。yield 每个 data 行的原始字符串。供 ProviderRouter 调用。"""
		safe_payload = self._sanitize_json_payload(payload)
		data = json.dumps(safe_payload, ensure_ascii=False).encode('utf-8')
		timeout = self._resolve_timeout_seconds(timeout_seconds)
		request = urllib.request.Request(url, data=data, headers=headers, method='POST')
		payload_dict = safe_payload if isinstance(safe_payload, dict) else {}

		# ── 诊断：每次请求前 dump payload 到临时文件 ──
		self._dump_request_payload(url, payload_dict, data)

		# ── 诊断：发送前结构校验 ──
		self._validate_payload_preflight(payload_dict, url)

		try:
			with self._open_url(request, timeout=timeout) as resp:
				for raw_line in resp:
					line = raw_line.decode('utf-8', errors='replace').rstrip('\r\n')
					if not line:
						continue
					if line.startswith(':'):
						continue
					if line.startswith('data: '):
						yield line[6:]
		except urllib.error.HTTPError as exc:
			# 读取响应体以获取服务端具体错误信息
			error_body = ""
			try:
				error_body = exc.read().decode("utf-8", errors="replace")[:2000]
			except Exception:
				pass
			# 计算请求体大小
			payload_size_kb = round(len(data) / 1024, 1) if data else 0
			# ── 立即输出到 stderr，确保在 PyQt/VSCode 终端可见 ──
			try:
				sys.stderr.write(f"[stream_sse] HTTP {exc.code}  payload={payload_size_kb}KB  error_body={error_body[:500]}\n")
				sys.stderr.flush()
			except Exception:
				pass
			# 记录完整诊断信息
			payload_dict = safe_payload if isinstance(safe_payload, dict) else {}
			model_name = payload_dict.get("model", "")
			msg_count = len(payload_dict.get("messages", []))
			tool_list = payload_dict.get("tools", [])
			tool_count = len(tool_list)
			# 前 10 个工具名摘要
			tool_names = []
			for t in tool_list[:10]:
				tool_names.append(t.get("function", {}).get("name", "") if isinstance(t, dict) else str(t)[:40])
			tool_summary = ", ".join(tool_names)
			if len(tool_list) > 10:
				tool_summary += f" ...(+{len(tool_list) - 10})"
			diag = (
				f"stream_sse HTTP {exc.code}: {url}\n"
				f"  model={model_name}  msgs={msg_count}  tools={tool_count}({tool_summary})  body_size={payload_size_kb}KB\n"
				f"  request_keys={list(payload_dict.keys())}\n"
			)
			if error_body:
				diag += f"  response_body={error_body[:500]}\n"
			# 400 时附加上下文
			if exc.code == 400:
				diag += (
					f"  常见原因: 模型名不支持、工具/function 格式不兼容、请求体过大(>{payload_size_kb}KB)、"
					f"或 API 路径错误。请检查模型提供商和工具定义。\n"
				)
			self._emit_monitor_event("stream_sse_error", {
				"url": url, "status": exc.code, "body": error_body[:500],
				"model": model_name, "msg_count": msg_count, "tool_count": tool_count,
				"payload_size_kb": payload_size_kb, "payload_keys": list(payload_dict.keys()),
			})
			# ── 400 诊断：将完整 payload 转储到文件 ──
			if exc.code == 400:
				try:
					import os
					dump_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "last_400_payload.json")
					dump_path = os.path.normpath(dump_path)
					dump_data = {
						"url": url,
						"status": exc.code,
						"error_body": error_body[:4000],
						"payload": safe_payload if isinstance(safe_payload, dict) else str(safe_payload)[:10000],
						"summary": {"model": model_name, "msg_count": msg_count, "tool_count": tool_count, "tools": tool_names, "payload_size_kb": payload_size_kb},
					}
					os.makedirs(os.path.dirname(dump_path), exist_ok=True)
					with open(dump_path, "w", encoding="utf-8") as df:
						json.dump(dump_data, df, ensure_ascii=False, indent=2, default=str)
					diag += f"  payload_dumped_to={dump_path}\n"
					try:
						sys.stderr.write(f"[stream_sse] payload dumped to {dump_path}\n")
						sys.stderr.flush()
					except Exception:
						pass
				except Exception as dump_exc:
					diag += f"  payload_dump_failed={dump_exc}\n"
			# 将服务端响应体直接嵌入异常消息，traceback 中即可见
			err_msg = diag + self._format_http_error(exc.code, error_body, url)
			raise RuntimeError(err_msg) from None
		except urllib.error.URLError as exc:
			raise RuntimeError(self._format_network_url_error(exc, url=url)) from None
		except ssl.SSLError as exc:
			raise RuntimeError(self._format_network_ssl_error(str(exc), url=url)) from None
		except OSError as exc:
			detail = str(exc or "")
			if self._looks_like_ssl_transport_error(detail):
				raise RuntimeError(self._format_network_ssl_error(detail, url=url)) from None
			raise RuntimeError(f"Network error: {detail}  endpoint={url}") from None

	def encode_image_base64(self, image_bytes: bytes) -> str:
		return base64.b64encode(image_bytes).decode("ascii")

	def chat_openai_compatible(
		self,
		base_url: str,
		api_key: str,
		model: str,
		messages: list[dict],
		tools: list[dict] | None = None,
		tool_choice: object | None = None,
		max_tokens: int | None = None,
		temperature: float | None = None,
		timeout_seconds: int | None = None,
		network_max_attempts: int | None = None,
	) -> tuple[str, list[dict]]:
		url = self._openai_chat_url(base_url)
		payload = {
			"model": model,
			"messages": messages,
			"stream": False,
		}
		if max_tokens is not None:
			try:
				payload["max_tokens"] = max(1, int(max_tokens))
			except Exception:
				pass
		if temperature is not None:
			try:
				payload["temperature"] = float(temperature)
			except Exception:
				pass
		if tools:
			payload["tools"] = tools
		if tool_choice is not None:
			payload["tool_choice"] = tool_choice
		headers = self._build_headers(api_key)
		self.clear_last_openai_assistant_message()
		self._emit_monitor_event(
			"llm_chat_request",
			{
				"provider": "openai_compatible",
				"model": str(model or ""),
				"endpoint": self._endpoint_host(url),
				"path": str(urllib.parse.urlparse(str(url or "")).path or ""),
				"message_count": len(messages) if isinstance(messages, list) else 0,
				"tool_count": len(tools) if isinstance(tools, list) else 0,
				"tool_names": self._monitor_tool_names(tools),
				"tool_choice": self._monitor_tool_choice(tool_choice),
			},
		)
		try:
			if timeout_seconds is None and network_max_attempts is None:
				data = self._post_json(url, payload, headers)
			else:
				data = self._post_json(
					url,
					payload,
					headers,
					timeout_seconds=timeout_seconds,
					max_attempts=network_max_attempts,
				)
		except urllib.error.HTTPError as exc:
			raise self._runtime_error_from_http_error(exc, url) from None
		except urllib.error.URLError as exc:
			raise RuntimeError(self._format_network_url_error(exc, url=url)) from None
		except ssl.SSLError as exc:
			raise RuntimeError(self._format_network_ssl_error(str(exc), url=url)) from None
		except OSError as exc:
			detail = str(exc or "")
			if self._looks_like_ssl_transport_error(detail):
				raise RuntimeError(self._format_network_ssl_error(detail, url=url)) from None
			raise RuntimeError(f"Network error: {detail}  endpoint={url}") from None
		content, tool_calls, assistant_message = self._extract_openai_text_tools_and_message(data)
		self._last_openai_assistant_message = assistant_message if isinstance(assistant_message, dict) else None
		self._emit_monitor_event(
			"llm_chat_response",
			{
				"provider": "openai_compatible",
				"model": str(model or ""),
				"endpoint": self._endpoint_host(url),
				"path": str(urllib.parse.urlparse(str(url or "")).path or ""),
				"content_chars": len(str(content or "")),
				"tool_call_count": len(tool_calls) if isinstance(tool_calls, list) else 0,
				"tool_call_names": self._monitor_tool_call_names(tool_calls),
				"finish_reason": self._monitor_finish_reason(data),
				"has_reasoning_content": self._monitor_has_assistant_field(data, "reasoning_content"),
			},
		)
		return content, tool_calls

	def clear_last_openai_assistant_message(self):
		self._last_openai_assistant_message = None

	def get_last_openai_assistant_message(self) -> dict[str, Any] | None:
		data = getattr(self, "_last_openai_assistant_message", None)
		if not isinstance(data, dict):
			return None
		return dict(data)

	def chat_openai_compatible_vision(self, base_url: str, api_key: str, model: str, messages: list[dict]) -> str:
		content, _ = self.chat_openai_compatible(base_url, api_key, model, messages)
		return content

	def embedding_openai_compatible(
		self,
		base_url: str,
		api_key: str,
		model: str,
		inputs: list[str],
	) -> list[list[float]]:
		url = self._openai_embeddings_url(base_url)
		payload = {
			"model": model,
			"input": inputs,
		}
		headers = self._build_headers(api_key)
		data = self._post_json(url, payload, headers)
		vectors: list[list[float]] = []
		rows = data.get("data") if isinstance(data, dict) else []
		if not isinstance(rows, list):
			return vectors
		for item in rows:
			if not isinstance(item, dict):
				continue
			emb = item.get("embedding")
			if not isinstance(emb, list):
				continue
			vec: list[float] = []
			for val in emb:
				try:
					vec.append(float(val))
				except Exception:
					vec = []
					break
			if vec:
				vectors.append(vec)
		return vectors

	def chat_ollama(self, base_url: str, model: str, messages: list[dict]) -> str:
		url = base_url.rstrip("/") + "/api/chat"
		payload = {"model": model, "messages": messages, "stream": False}
		data = self._post_json(url, payload, self._build_headers())
		return self._extract_ollama_text(data)

	def fetch_ollama_models(self, base_url: str) -> list[str]:
		url = base_url.rstrip("/") + "/api/tags"
		data = self._get_json(url, self._build_headers())
		models = data.get("models") if isinstance(data, dict) else []
		if not isinstance(models, list):
			return []
		result = []
		for item in models:
			if not isinstance(item, dict):
				continue
			name = str(item.get("name", "")).strip()
			if name:
				result.append(name)
		return result

	def fetch_openai_compatible_models(self, base_url: str, api_key: str) -> list[str]:
		infos = self.fetch_openai_compatible_model_infos(base_url, api_key)
		return [str(item.get("id", "") or "").strip() for item in infos if str(item.get("id", "") or "").strip()]

	def fetch_openai_compatible_model_infos(self, base_url: str, api_key: str) -> list[dict[str, Any]]:
		headers = self._build_headers(api_key)
		attempts: list[tuple[str, str]] = [
			(self._openai_models_url(base_url), "models"),
		]
		if self._is_azure_inference_base_url(base_url):
			attempts.extend([
				("https://api.github.com/models", "github_models"),
				("https://models.github.ai/catalog/models", "catalog"),
			])

		errors: list[str] = []
		for url, label in attempts:
			try:
				data = self._get_json(url, headers)
			except RuntimeError as exc:
				errors.append(f"{label}:{exc}")
				continue

			models = self._extract_model_infos_flexible(data)
			if models:
				return models
			errors.append(f"{label}:no_model_name")

		error_text = " | ".join(errors) if errors else "unknown"
		raise RuntimeError(f"Failed to fetch models: {error_text}")

	def fetch_anthropic_models(self, base_url: str, api_key: str) -> list[str]:
		url = self._anthropic_base_url(base_url) + "/models"
		headers = self._build_headers()
		headers["x-api-key"] = api_key
		headers["anthropic-version"] = "2023-06-01"
		data = self._get_json(url, headers)
		return self._extract_model_ids(data, "data", "id")

	def fetch_gemini_models(self, base_url: str, api_key: str) -> list[str]:
		url = base_url.rstrip("/") + "/models"
		if api_key:
			url = f"{url}?key={urllib.parse.quote(api_key)}"
		data = self._get_json(url, self._build_headers())
		raw_names = self._extract_model_ids(data, "models", "name")
		result = []
		for name in raw_names:
			if name.startswith("models/"):
				name = name[len("models/"):]
			if name:
				result.append(name)
		return result

	def chat_ollama_with_images(self, base_url: str, model: str, user_text: str, images_b64: list[str]) -> str:
		url = base_url.rstrip("/") + "/api/chat"
		payload = {
			"model": model,
			"stream": False,
			"messages": [
				{
					"role": "user",
					"content": user_text,
					"images": images_b64,
				}
			],
		}
		data = self._post_json(url, payload, self._build_headers())
		return self._extract_ollama_text(data)

	def chat_anthropic(self, base_url: str, api_key: str, model: str, messages: list[dict]) -> str:
		url = self._anthropic_messages_url(base_url)
		norm_messages = [self._as_anthropic_message(m) for m in messages]
		payload = {
			"model": model,
			"max_tokens": 2048,
			"messages": norm_messages,
		}
		headers = self._build_headers(api_key)
		headers["anthropic-version"] = "2023-06-01"
		data = self._post_json(url, payload, headers)
		return self._extract_anthropic_text(data)

	def chat_anthropic_vision(self, base_url: str, api_key: str, model: str, messages: list[dict]) -> str:
		return self.chat_anthropic(base_url, api_key, model, messages)

	def chat_gemini(self, base_url: str, api_key: str, model: str, contents: list[dict], system_prompt: str | None = None) -> str:
		url = base_url.rstrip("/") + f"/models/{model}:generateContent"
		if api_key:
			url = f"{url}?key={urllib.parse.quote(api_key)}"
		payload: dict[str, object] = {"contents": contents}
		if system_prompt:
			payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
		data = self._post_json(url, payload, self._build_headers())
		return self._extract_gemini_text(data)

	def chat_gemini_vision(self, base_url: str, api_key: str, model: str, contents: list[dict], system_prompt: str | None = None) -> str:
		return self.chat_gemini(base_url, api_key, model, contents, system_prompt)

	# -------------------- helpers --------------------
	def _build_headers(self, api_key: str | None = None) -> dict:
		headers = {
			"Content-Type": "application/json",
			# Prefer non-persistent connections to reduce stale keep-alive EOF/chunk glitches.
			"Connection": "close",
		}
		if api_key:
			headers["Authorization"] = f"Bearer {api_key}"
		return headers

	def _openai_chat_url(self, base_url: str) -> str:
		base = base_url.rstrip("/")
		if self._is_azure_inference_base_url(base_url):
			return base + "/chat/completions"
		if base.endswith("/v1"):
			return base + "/chat/completions"
		return base + "/v1/chat/completions"

	def _openai_models_url(self, base_url: str) -> str:
		base = base_url.rstrip("/")
		if self._is_azure_inference_base_url(base_url):
			return base + "/models"
		if base.endswith("/v1"):
			return base + "/models"
		return base + "/v1/models"

	def _openai_embeddings_url(self, base_url: str) -> str:
		base = base_url.rstrip("/")
		if self._is_azure_inference_base_url(base_url):
			return base + "/embeddings"
		if base.endswith("/v1"):
			return base + "/embeddings"
		return base + "/v1/embeddings"

	@staticmethod
	def _anthropic_base_url(base_url: str) -> str:
		"""归一化 Anthropic base_url，自动补全 /v1。"""
		base = base_url.rstrip("/")
		if base.endswith("/v1"):
			return base
		return base + "/v1"

	@staticmethod
	def _anthropic_messages_url(base_url: str) -> str:
		"""拼接 Anthropic Messages 端点。自动补全 /v1。"""
		base = base_url.rstrip("/")
		if base.endswith("/v1/messages"):
			return base
		if base.endswith("/v1"):
			return base + "/messages"
		return base + "/v1/messages"

	def _is_azure_inference_base_url(self, base_url: str) -> bool:
		hostname = (urllib.parse.urlparse(base_url).hostname or "").lower()
		return hostname == "models.inference.ai.azure.com"

	def _proxy_handlers(self) -> list:
		"""Return proxy handlers based on env vars or system proxy settings."""
		handlers: list = []

		env_https = self._get_env_proxy_url("https")
		env_http = self._get_env_proxy_url("http")
		if env_https or env_http:
			proxy_map: dict[str, str] = {}
			if env_http:
				proxy_map["http"] = env_http
			if env_https:
				proxy_map["https"] = env_https
			handlers.append(urllib.request.ProxyHandler(proxy_map))
			return handlers

		# Fallback: read system proxy on Windows (Clash sets this in system settings).
		try:
			import platform
			if platform.system() == "Windows":
				import winreg
				with winreg.OpenKey(
					winreg.HKEY_CURRENT_USER,
					r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
				) as key:
					enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
					if int(enabled or 0):
						server, _ = winreg.QueryValueEx(key, "ProxyServer")
						server = str(server or "").strip()
						if server and ":" in server:
							proxy_url = f"http://{server}"
							handlers.append(urllib.request.ProxyHandler({
								"http": proxy_url,
								"https": proxy_url,
							}))
		except Exception:
			pass

		return handlers

	def _get_env_proxy_url(self, scheme: str) -> str:
		"""Read proxy URL from environment variables for the given scheme."""
		if scheme == "https":
			keys = ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
		else:
			keys = ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")
		for key in keys:
			value = str(os.environ.get(key, "") or "").strip()
			if value:
				return value
		return ""

	def _get_opener(self) -> urllib.request.OpenerDirector | None:
		"""Return a cached proxy-aware opener, or None if no proxy is configured."""
		if self._proxy_opener is not None:
			return self._proxy_opener
		handlers = self._proxy_handlers()
		if not handlers:
			return None
		self._proxy_opener = urllib.request.build_opener(*handlers)
		return self._proxy_opener

	def _open_url(self, request: urllib.request.Request, timeout: int):
		"""Open a request using proxy-aware opener if available, else default."""
		opener = self._get_opener()
		if opener is not None:
			return opener.open(request, timeout=timeout)
		return urllib.request.urlopen(request, timeout=timeout)

	def _post_json(
		self,
		url: str,
		payload: dict,
		headers: dict,
		timeout_seconds: int | None = None,
		max_attempts: int | None = None,
	) -> dict:
		safe_payload = self._sanitize_json_payload(payload)
		data = json.dumps(safe_payload, ensure_ascii=False).encode("utf-8")
		if timeout_seconds is None and max_attempts is None:
			return self._request_json(url, headers=headers, method="POST", data=data)
		return self._request_json(
			url,
			headers=headers,
			method="POST",
			data=data,
			timeout_seconds=timeout_seconds,
			max_attempts=max_attempts,
		)

	def _dump_request_payload(self, url, payload_dict, data_bytes):
		"""诊断用：每次流式请求前将 payload 保存到临时文件。

		发生 400 时可直接查看该文件定位具体哪个字段导致服务端拒绝。
		文件路径打印到 stderr，在 VSCode 调试控制台可见。
		"""
		try:
			import os as _os
			dump_dir = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..")
			dump_dir = _os.path.normpath(dump_dir)
			_os.makedirs(dump_dir, exist_ok=True)
			dump_path = _os.path.join(dump_dir, "last_request_payload.json")

			model_name = payload_dict.get("model", "?") if isinstance(payload_dict, dict) else "?"
			msg_count = len(payload_dict.get("messages", [])) if isinstance(payload_dict, dict) else 0

			# 收集消息角色序列（用于快速诊断角色顺序问题）
			role_seq = []
			for m in (payload_dict.get("messages", []) if isinstance(payload_dict, dict) else []):
				if isinstance(m, dict):
					r = str(m.get("role", "?") or "?")
					tc = m.get("tool_calls")
					has_tc = f"+tc({len(tc)})" if tc else ""
					content_val = m.get("content")
					if isinstance(content_val, list):
						ct = "/".join(str(b.get("type", "?")) for b in content_val if isinstance(b, dict))
						role_seq.append(f"{r}[content_blocks:{ct}]{has_tc}")
					elif isinstance(content_val, str):
						role_seq.append(f"{r}({len(content_val)}ch){has_tc}")
					elif content_val is None:
						role_seq.append(f"{r}(None){has_tc}")
					else:
						role_seq.append(f"{r}({type(content_val).__name__}){has_tc}")

			tool_names = []
			for t in (payload_dict.get("tools", []) if isinstance(payload_dict, dict) else []):
				if isinstance(t, dict):
					fn = t.get("function", {}) if isinstance(t.get("function"), dict) else {}
					tool_names.append(str(fn.get("name", "?") or "?"))

			summary = {
				"url": str(url),
				"model": model_name,
				"msg_count": msg_count,
				"role_sequence": role_seq,
				"tool_count": len(tool_names),
				"tool_names": tool_names[:30],
				"payload_size_kb": round(len(data_bytes) / 1024, 1),
			}

			# 保存 summary + 完整 payload（截断超长内容）
			safe = payload_dict
			if isinstance(safe, dict):
				msgs = safe.get("messages", [])
				if isinstance(msgs, list) and len(msgs) > 50:
					# 超过 50 条消息时只保留首尾
					safe = dict(safe)
					safe["messages"] = msgs[:5] + [{"_truncated": f"...{len(msgs)-10} messages omitted..."}] + msgs[-5:]
				for m in (safe.get("messages") or []):
					if isinstance(m, dict) and isinstance(m.get("content"), str):
						c = m["content"]
						if len(c) > 2000:
							m["content"] = c[:2000] + f"...[truncated, total {len(c)} chars]"

			with open(dump_path, "w", encoding="utf-8") as df:
				json.dump({"summary": summary, "payload": safe}, df, ensure_ascii=False, indent=2, default=str)

			# 打印到 stderr
			try:
				sys.stderr.write(
					f"[stream_sse] payload -> {dump_path}  "
					f"model={model_name}  msgs={msg_count}  tools={len(tool_names)}  "
					f"size={summary['payload_size_kb']}KB  "
					f"roles={' > '.join(role_seq[-8:])}\n"
				)
				sys.stderr.flush()
			except Exception:
				pass
		except Exception:
			pass  # 诊断失败不能阻塞正常请求

	def _sanitize_json_payload(self, value):
		if isinstance(value, str):
			return self._strip_invalid_json_surrogates(value)
		if isinstance(value, list):
			return [self._sanitize_json_payload(item) for item in value]
		if isinstance(value, tuple):
			return [self._sanitize_json_payload(item) for item in value]
		if isinstance(value, dict):
			normalized = {}
			for key, item in value.items():
				normalized_key = self._strip_invalid_json_surrogates(str(key))
				normalized[normalized_key] = self._sanitize_json_payload(item)
			return normalized
		return value

	def _validate_payload_preflight(self, payload_dict, url):
		"""发送前快速诊断：检查可能导致 400 的结构性问题。输出到 stderr。"""
		if not isinstance(payload_dict, dict):
			return
		try:
			issues = []
			messages = payload_dict.get("messages", [])
			if not isinstance(messages, list):
				issues.append("messages is not a list")
			else:
				# 收集 assistant tool_call_ids
				assistant_tc_ids = set()
				for i, m in enumerate(messages):
					if not isinstance(m, dict):
						issues.append(f"msg[{i}] is not a dict: {type(m).__name__}")
						continue
					role = m.get("role", "")
					if role == "assistant":
						for tc in (m.get("tool_calls") or []):
							if isinstance(tc, dict):
								tc_id = str(tc.get("id", "") or "")
								if tc_id:
									assistant_tc_ids.add(tc_id)

				# 检查每条消息
				for i, m in enumerate(messages):
					if not isinstance(m, dict):
						continue
					role = m.get("role", "")
					content = m.get("content")

					# 孤儿 tool 消息
					if role == "tool":
						tc_id = str(m.get("tool_call_id", "") or "")
						if tc_id and tc_id not in assistant_tc_ids:
							issues.append(f"ORPHAN tool_result at msg[{i}]: tool_call_id={tc_id} has NO preceding assistant tool_calls -> WILL CAUSE 400")
						if not tc_id:
							issues.append(f"msg[{i}] role=tool: missing tool_call_id")

					# content 是 list（Anthropic 格式混入 OpenAI 请求）
					if isinstance(content, list):
						block_types = [str(b.get("type", "?")) for b in content if isinstance(b, dict)]
						issues.append(f"msg[{i}] role={role}: content is LIST with blocks {block_types} -> WILL CAUSE 400 on non-Anthropic endpoints")

					# content 为 None 的 assistant 且无 tool_calls
					if role == "assistant" and content is None and not m.get("tool_calls"):
						issues.append(f"msg[{i}] role=assistant: content=None without tool_calls")

			# 检查 tools
			tools = payload_dict.get("tools", [])
			if isinstance(tools, list):
				for i, t in enumerate(tools):
					if not isinstance(t, dict):
						issues.append(f"tool[{i}] is not a dict")
						continue
					if t.get("type") != "function":
						issues.append(f"tool[{i}]: type is not 'function'")
					fn = t.get("function")
					if not isinstance(fn, dict):
						issues.append(f"tool[{i}]: function is not a dict")
						continue
					if not fn.get("name"):
						issues.append(f"tool[{i}]: missing function.name")
					params = fn.get("parameters")
					if params is None:
						issues.append(f"tool[{i}] '{fn.get('name','?')}': parameters is None -> MAY CAUSE 400")
					elif isinstance(params, dict) and len(params) > 0 and params.get("type") != "object":
						issues.append(f"tool[{i}] '{fn.get('name','?')}': parameters.type={params.get('type')!r} (expected 'object')")

			if issues:
				sys.stderr.write(f"[stream_sse] PREFLIGHT WARNINGS for {url}:\n")
				for issue in issues:
					sys.stderr.write(f"  [!] {issue}\n")
				sys.stderr.flush()
		except Exception:
			pass  # 诊断失败不能阻塞请求

	def _strip_invalid_json_surrogates(self, text: str) -> str:
		raw = str(text or "")
		if not raw:
			return ""
		return "".join(ch for ch in raw if not (0xD800 <= ord(ch) <= 0xDFFF))

	def get_json(self, url: str, headers: dict) -> dict:
		"""HTTP GET JSON。供 ProviderRouter / Adapter 模型列表等场景调用。"""
		return self._request_json(url, headers=headers, method="GET")

	def _get_json(self, url: str, headers: dict) -> dict:
		return self.get_json(url, headers)

	def _request_json(
		self,
		url: str,
		headers: dict,
		method: str,
		data: bytes | None = None,
		timeout_seconds: int | None = None,
		max_attempts: int | None = None,
	) -> dict:
		timeout = self._resolve_timeout_seconds(timeout_seconds)
		max_attempts = self._resolve_network_max_attempts(max_attempts)
		last_error: RuntimeError | None = None
		retried = False

		for attempt in range(max_attempts):
			request = urllib.request.Request(url, data=data, headers=headers, method=method)
			retry_after_seconds: float | None = None
			try:
				with self._open_url(request, timeout=timeout) as resp:
					body, is_complete = self._read_response_text(resp)
					if not body.strip():
						last_error = RuntimeError("Network error: empty response body")
						if (attempt + 1) < max_attempts and self._is_transient_network_error(last_error):
							retried = True
							self._sleep_before_network_retry(url, method, attempt, max_attempts, last_error)
							continue
						raise last_error from None
					if not is_complete:
						# If body is partial and not valid JSON, we treat it as transient and retry.
						try:
							return json.loads(body)
						except json.JSONDecodeError:
							last_error = RuntimeError("Network error: incomplete read (partial body is not valid JSON)")
							if (attempt + 1) < max_attempts and self._is_transient_network_error(last_error):
								retried = True
								self._sleep_before_network_retry(url, method, attempt, max_attempts, last_error)
								continue
							raise last_error from None
					try:
						return json.loads(body)
					except json.JSONDecodeError:
						return {"text": body}
			except http.client.IncompleteRead as exc:
				partial = bytes(getattr(exc, "partial", b"") or b"")
				if partial:
					partial_text = partial.decode("utf-8", errors="replace")
					try:
						return json.loads(partial_text)
					except json.JSONDecodeError:
						pass
				last_error = RuntimeError(f"Network error: incomplete read ({exc})")
			except http.client.RemoteDisconnected as exc:
				last_error = RuntimeError(f"Network error: remote closed connection ({str(exc) or 'no response'})")
			except http.client.BadStatusLine as exc:
				last_error = RuntimeError(f"Network error: bad status line ({exc})")
			except RuntimeError as exc:
				last_error = RuntimeError(str(exc))
			except urllib.error.HTTPError as exc:
				err_body = self._read_http_error_body(exc)
				if self._looks_like_vision_capability_error(exc.code, err_body):
					raise RuntimeError(f"Model capability error: vision/image input is not supported by current model. detail={err_body}") from None
				last_error = RuntimeError(self._format_http_error(exc.code, err_body, url))
				retry_after_seconds = self._retry_after_delay_seconds(exc)
				if not self._is_retryable_http_status(exc.code):
					self._emit_network_failed(
						url,
						method,
						attempt + 1,
						max_attempts,
						last_error,
						retried=retried,
						retry_exhausted=False,
						transient=False,
						status_code=exc.code,
					)
					raise last_error from None
			except ssl.SSLError as exc:
				last_error = RuntimeError(self._format_network_ssl_error(str(exc), url=url))
			except (socket.timeout, TimeoutError) as exc:
				last_error = RuntimeError(f"Network timeout after {timeout}s: {exc}")
			except urllib.error.URLError as exc:
				last_error = RuntimeError(self._format_network_url_error(exc, url=url))
			except ValueError as exc:
				detail = str(exc or "")
				lower = detail.lower()
				if "base 16" in lower or "invalid literal for int() with base 16" in lower:
					last_error = RuntimeError(f"Network error: invalid chunk length while reading response ({exc})")
				else:
					last_error = RuntimeError(f"Network error: malformed response stream ({detail})")
			except OSError as exc:
				detail = str(exc or "")
				if self._looks_like_ssl_transport_error(detail):
					last_error = RuntimeError(self._format_network_ssl_error(detail, url=url))
				else:
					last_error = RuntimeError(f"Network error: {detail}")

			if (attempt + 1) < max_attempts and self._is_transient_network_error(last_error):
				retried = True
				self._sleep_before_network_retry(
					url,
					method,
					attempt,
					max_attempts,
					last_error,
					retry_after_seconds=retry_after_seconds,
				)
				continue
			if last_error is not None:
				transient = self._is_transient_network_error(last_error)
				if retried or transient:
					final_error = RuntimeError(self._format_retry_exhausted_error(url, last_error, attempt + 1, retried))
					self._emit_network_failed(
						url,
						method,
						attempt + 1,
						max_attempts,
						final_error,
						retried=retried,
						retry_exhausted=True,
						transient=transient,
					)
					raise final_error from None
				self._emit_network_failed(
					url,
					method,
					attempt + 1,
					max_attempts,
					last_error,
					retried=retried,
					retry_exhausted=False,
					transient=False,
				)
				raise last_error from None

		raise RuntimeError("Network error: unknown")

	def _read_response_text(self, resp) -> tuple[str, bool]:
		transfer_encoding = ""
		try:
			get_header = getattr(resp, "getheader", None)
			if callable(get_header):
				transfer_encoding = str(get_header("Transfer-Encoding", "") or "").lower()
			else:
				headers = getattr(resp, "headers", None)
				if headers is not None:
					transfer_encoding = str(headers.get("Transfer-Encoding", "") or "").lower()
		except Exception:
			transfer_encoding = ""

		raw = b""
		try:
			fp = getattr(resp, "fp", None)
			if fp is not None and hasattr(fp, "read"):
				raw = fp.read()
			else:
				raw = resp.read()
		except http.client.IncompleteRead as exc:
			raw = bytes(getattr(exc, "partial", b"") or b"")
			if "chunked" not in transfer_encoding:
				return raw.decode("utf-8", errors="replace"), False
		except ValueError as exc:
			detail = str(exc or "").lower()
			if "base 16" in detail or "invalid literal for int() with base 16" in detail:
				return "", False
			raise
		except (socket.timeout, TimeoutError):
			raise
		except OSError:
			return "", False

		raw = bytes(raw or b"")
		if "chunked" in transfer_encoding:
			body, is_complete = self._decode_chunked_body(raw)
			return body.decode("utf-8", errors="replace"), is_complete

		content_length = None
		try:
			get_header = getattr(resp, "getheader", None)
			if callable(get_header):
				raw_length = str(get_header("Content-Length", "") or "").strip()
				content_length = int(raw_length) if raw_length else None
		except Exception:
			content_length = None
		is_complete = content_length is None or len(raw) >= content_length
		return raw.decode("utf-8", errors="replace"), is_complete

	def _decode_chunked_body(self, raw: bytes) -> tuple[bytes, bool]:
		data = bytes(raw or b"")
		if not data:
			return b"", False

		output = bytearray()
		pos = 0
		total = len(data)
		while pos < total:
			line_end = data.find(b"\r\n", pos)
			line_break_len = 2
			if line_end < 0:
				line_end = data.find(b"\n", pos)
				line_break_len = 1
			if line_end < 0:
				return bytes(output), False

			size_text = data[pos:line_end].split(b";", 1)[0].strip()
			pos = line_end + line_break_len
			if not size_text:
				return bytes(output), False
			try:
				chunk_size = int(size_text, 16)
			except ValueError:
				return bytes(output), False
			if chunk_size == 0:
				return bytes(output), True

			chunk_end = pos + chunk_size
			if chunk_end > total:
				output.extend(data[pos:total])
				return bytes(output), False
			output.extend(data[pos:chunk_end])
			pos = chunk_end

			if data[pos:pos + 2] == b"\r\n":
				pos += 2
			elif data[pos:pos + 1] == b"\n":
				pos += 1
			elif pos < total:
				return bytes(output), False
			else:
				return bytes(output), False
		return bytes(output), False

	def _format_network_ssl_error(self, detail: str, url: str = "") -> str:
		clean_detail = str(detail or "").strip()
		detail_lower = clean_detail.lower()
		# 根据具体 SSL 错误给出针对性建议
		if "unexpected_eof" in detail_lower or "eof occurred" in detail_lower:
			specific = (
				"SSL 协议不匹配: 服务端在 TLS 握手完成前关闭了连接。\n"
				"  ▶ 最常见: Base URL 填了 https:// 但实际只支持 http://（或反过来）。"
				"请检查地址的协议前缀。\n"
				"  ▶ 可能: 该端口上运行的是 HTTP 而非 HTTPS 服务。"
				"尝试将 https 换为 http。\n"
				"  ▶ 可能: 服务端不支持当前 TLS 版本，或正在重启/过载。"
				"稍后重试。"
			)
		elif "certificate verify failed" in detail_lower or "certificate" in detail_lower:
			specific = (
				"SSL 证书验证失败: 服务端证书不受信任。\n"
				"  ▶ 可能: 代理/VPN 正在拦截 HTTPS 流量。"
				"尝试关闭代理或配置其 SSL 证书。\n"
				"  ▶ 可能: 自签名证书。"
				"若非生产环境，可暂时绕过验证。"
			)
		elif "wrong version number" in detail_lower:
			specific = (
				"SSL/TLS 版本不匹配。\n"
				"  ▶ 最常见: Base URL 填了 https:// 但端口是 HTTP 服务（如 80）。"
				"检查 URL 协议。\n"
				"  ▶ 可能: 服务端仅支持旧版 TLS，或需要新版。"
			)
		elif "handshake" in detail_lower:
			specific = (
				"SSL/TLS 握手失败: 服务端拒绝或中断了连接。\n"
				"  ▶ 可能: 需要代理/VPN 才能访问该地址。\n"
				"  ▶ 可能: 服务端 TLS 配置异常或正在维护。"
			)
		else:
			specific = (
				"HTTPS/TLS 连接在握手或传输中被中断。\n"
				"  ▶ 常见原因: 未开启代理/VPN、代理不可用、网络拦截、"
				"服务端限流，或 Base URL 的 http/https 协议不匹配。"
			)
		ep = f"\n  endpoint={url}" if url else ""
		return f"Network SSL error: {specific}{ep}\n  raw_detail={clean_detail}"

	def _format_network_url_error(self, exc: urllib.error.URLError, url: str = "") -> str:
		reason_obj = getattr(exc, "reason", exc)
		reason = str(reason_obj)
		reason_lower = reason.lower()
		if isinstance(reason_obj, ssl.SSLError):
			return self._format_network_ssl_error(reason, url=url)
		if self._looks_like_ssl_transport_error(reason):
			return self._format_network_ssl_error(reason, url=url)
		if isinstance(reason_obj, socket.gaierror) or "getaddrinfo" in reason_lower or "name resolution" in reason_lower:
			ep = f" endpoint={url}" if url else ""
			return (
				"Network DNS error: 模型服务域名无法解析。"
				"请检查 Base URL 拼写、DNS 或代理/VPN 设置。"
				f"{ep} detail={reason}"
			)
		if "timed out" in reason.lower() or "timeout" in reason.lower():
			ep = f" endpoint={url}" if url else ""
			return f"Network timeout: 模型服务请求超时，请稍后重试，或检查网络代理/VPN。{ep} detail={reason}"
		ep = f" endpoint={url}" if url else ""
		return f"Network error: 模型服务连接失败，请检查网络、代理/VPN、Base URL 和 API Key。{ep} detail={reason}"

	def _sleep_before_network_retry(
		self,
		url: str,
		method: str,
		attempt: int,
		max_attempts: int,
		err: Exception | None,
		*,
		retry_after_seconds: float | None = None,
	):
		delay = self._network_retry_delay_seconds(attempt, err, retry_after_seconds=retry_after_seconds)
		payload = self._build_network_monitor_payload(url, method, attempt + 1, max_attempts, err)
		payload.update(
			{
				"next_attempt": int(attempt) + 2,
				"delay_ms": int(delay * 1000),
				"retry_after_ms": int(float(retry_after_seconds) * 1000) if retry_after_seconds is not None else 0,
			}
		)
		self._emit_monitor_event("llm_network_retry", payload)
		time.sleep(delay)

	def _emit_network_failed(
		self,
		url: str,
		method: str,
		attempt: int,
		max_attempts: int,
		err: Exception | None,
		*,
		retried: bool,
		retry_exhausted: bool,
		transient: bool,
		status_code: int | None = None,
	):
		payload = self._build_network_monitor_payload(url, method, attempt, max_attempts, err)
		payload.update(
			{
				"retried": bool(retried),
				"retry_exhausted": bool(retry_exhausted),
				"transient": bool(transient),
			}
		)
		if status_code is not None:
			payload["status_code"] = int(status_code)
		self._emit_monitor_event("llm_network_failed", payload)

	def _build_network_monitor_payload(
		self,
		url: str,
		method: str,
		attempt: int,
		max_attempts: int,
		err: Exception | None,
	) -> dict[str, Any]:
		path = ""
		try:
			path = str(urllib.parse.urlparse(str(url or "")).path or "")
		except Exception:
			path = ""
		return {
			"method": str(method or "").upper(),
			"endpoint": self._endpoint_host(url),
			"path": path,
			"attempt": max(1, int(attempt or 1)),
			"max_attempts": max(1, int(max_attempts or 1)),
			"error": self._monitor_error_preview(err),
		}

	def _monitor_error_preview(self, err: Exception | str | None, max_chars: int = 500) -> str:
		text = str(err or "").strip()
		limit = max(80, int(max_chars or 500))
		if len(text) <= limit:
			return text
		return text[:limit] + "..."

	def _emit_monitor_event(self, event_type: str, payload: dict[str, Any] | None = None):
		callback = getattr(self, "_monitor_event_callback", None)
		if not callable(callback):
			return
		try:
			callback(str(event_type or "unknown"), dict(payload) if isinstance(payload, dict) else {})
		except Exception:
			pass

	def _monitor_tool_names(self, tools: list[dict] | None) -> list[str]:
		names: list[str] = []
		for item in tools if isinstance(tools, list) else []:
			if not isinstance(item, dict):
				continue
			function = item.get("function")
			if not isinstance(function, dict):
				continue
			name = str(function.get("name", "") or "").strip()
			if name:
				names.append(name)
		return names[:80]

	def _monitor_tool_call_names(self, tool_calls: list[dict] | None) -> list[str]:
		names: list[str] = []
		for item in tool_calls if isinstance(tool_calls, list) else []:
			if not isinstance(item, dict):
				continue
			function = item.get("function")
			if not isinstance(function, dict):
				continue
			name = str(function.get("name", "") or "").strip()
			if name:
				names.append(name)
		return names[:80]

	def _monitor_tool_choice(self, tool_choice: object | None) -> str:
		if tool_choice is None:
			return ""
		if isinstance(tool_choice, str):
			return tool_choice[:120]
		if isinstance(tool_choice, dict):
			function = tool_choice.get("function")
			if isinstance(function, dict):
				name = str(function.get("name", "") or "").strip()
				if name:
					return f"function:{name}"
			choice_type = str(tool_choice.get("type", "") or "").strip()
			return choice_type[:120]
		return str(tool_choice or "")[:120]

	def _monitor_finish_reason(self, data: dict) -> str:
		try:
			choices = data.get("choices") or []
			if choices and isinstance(choices[0], dict):
				return str(choices[0].get("finish_reason", "") or "")[:120]
		except Exception:
			pass
		return ""

	def _monitor_has_assistant_field(self, data: dict, field_name: str) -> bool:
		try:
			choices = data.get("choices") or []
			if choices and isinstance(choices[0], dict):
				message = choices[0].get("message") or {}
				return isinstance(message, dict) and bool(message.get(field_name))
		except Exception:
			pass
		return False

	def _looks_like_ssl_transport_error(self, detail: str) -> bool:
		text = str(detail or "").lower()
		ssl_keywords = [
			"ssl",
			"tls",
			"record layer failure",
			"unexpected_eof",
			"unexpected eof",
			"eof occurred in violation of protocol",
			"wrong version number",
			"certificate verify failed",
			"handshake",
			"decryption failed or bad record mac",
		]
		return any(keyword in text for keyword in ssl_keywords)

	def _read_http_error_body(self, exc: urllib.error.HTTPError) -> str:
		try:
			body = exc.read()
		except Exception:
			body = b""
		if isinstance(body, bytes):
			return body.decode("utf-8", errors="replace")
		return str(body or "")

	def _runtime_error_from_http_error(self, exc: urllib.error.HTTPError, url: str = "") -> RuntimeError:
		body = self._read_http_error_body(exc)
		if self._looks_like_vision_capability_error(exc.code, body):
			return RuntimeError(f"Model capability error: vision/image input is not supported by current model. detail={body}")
		return RuntimeError(self._format_http_error(exc.code, body, url))

	def _format_http_error_from_stream(self, exc: urllib.error.HTTPError, url: str = "") -> str:
		"""Format HTTPError from streaming endpoints (stream_sse / chat_stream)."""
		try:
			body = exc.read()
		except Exception:
			body = b""
		err_body = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body or "")
		return self._format_http_error(exc.code, err_body, url)

	def _format_http_error(self, status_code: int, body: str, url: str = "") -> str:
		detail = str(body or "").strip()
		if len(detail) > 800:
			detail = detail[:800] + "..."

		endpoint_hint = ""
		try:
			parsed = urllib.parse.urlparse(str(url or ""))
			if parsed.scheme and parsed.netloc:
				endpoint_hint = f" endpoint={parsed.scheme}://{parsed.netloc}"
		except Exception:
			endpoint_hint = ""

		if int(status_code) == 401:
			return (
				"HTTP 401 Unauthorized: API Key 无效、已过期，或当前 Base URL 不接受该密钥。"
				"请在设置里的语言模型配置中检查 API Key、Base URL 和模型供应商。"
				f"{endpoint_hint} detail={detail}"
			)
		if int(status_code) == 403:
			return (
				"HTTP 403 Forbidden: 当前账号或 API Key 没有访问该模型/接口的权限。"
				"请检查模型权限、额度或供应商访问控制。"
				f"{endpoint_hint} detail={detail}"
			)
		if int(status_code) == 404:
			return (
				"HTTP 404 Not Found: Base URL、模型名或接口路径可能不正确。"
				"请确认 Base URL 是否应填写到服务根地址或 /v1。"
				f"{endpoint_hint} detail={detail}"
			)
		if int(status_code) == 400:
			suggest = ""
			try:
				s = str(body or "").lower()
				if "model" in s or "not found" in s or "not supported" in s or "invalid model" in s or "不" in s or "不存在" in s:
					suggest += " 可能是模型名不支持当前 API。"
				if "tool" in s or "function" in s or "工具" in s:
					suggest += " 可能是工具/function 定义格式不兼容。"
				if "token" in s or "limit" in s or "context" in s or "max" in s or "太长" in s or "超出" in s:
					suggest += " 可能是请求内容超出 token 上限。"
				if not suggest:
					suggest = " 请检查模型名、Base URL 是否拼写正确，或工具定义是否兼容。"
			except Exception:
				suggest = ""
			return f"HTTP 400 Bad Request:{endpoint_hint} detail={detail}{suggest}"
		return f"HTTP {status_code}: {detail}"

	def _resolve_timeout_seconds(self, override: int | None = None) -> int:
		if override is not None:
			try:
				value = int(override)
			except Exception:
				value = 8
			return max(1, min(value, 600))
		raw = str(os.environ.get("SLICEAD_LLM_TIMEOUT_SECONDS", "180") or "180").strip()
		try:
			value = int(raw)
		except Exception:
			value = 180
		return max(30, min(value, 600))

	def _resolve_network_max_attempts(self, override: int | None = None) -> int:
		if override is not None:
			try:
				value = int(override)
			except Exception:
				value = 1
			return max(1, min(value, 5))
		raw = str(os.environ.get("SLICEAD_LLM_NETWORK_RETRIES", "4") or "4").strip()
		try:
			value = int(raw)
		except Exception:
			value = 4
		return max(1, min(value, 5))

	def _network_retry_delay_seconds(
		self,
		attempt: int,
		err: Exception | None,
		*,
		retry_after_seconds: float | None = None,
	) -> float:
		if retry_after_seconds is not None:
			try:
				return max(0.0, min(float(retry_after_seconds), 10.0))
			except Exception:
				pass
		# Short bounded backoff to smooth transient TLS/connection hiccups.
		base = self._resolve_retry_base_delay_seconds()
		if err is not None and self._looks_like_ssl_transport_error(str(err)):
			base = max(base, 0.9)
		delay = base * (2 ** max(0, int(attempt)))
		jitter = random.uniform(0.0, min(0.25, base * 0.35))
		return min(3.5, delay + jitter)

	def _resolve_retry_base_delay_seconds(self) -> float:
		raw = str(os.environ.get("SLICEAD_LLM_RETRY_BASE_DELAY_MS", "600") or "600").strip()
		try:
			value_ms = float(raw)
		except Exception:
			value_ms = 600.0
		return max(0.1, min(value_ms / 1000.0, 2.0))

	def _retry_after_delay_seconds(self, exc: urllib.error.HTTPError) -> float | None:
		headers = getattr(exc, "headers", None)
		raw_value = ""
		try:
			if headers is not None:
				raw_value = str(headers.get("Retry-After", "") or "").strip()
		except Exception:
			raw_value = ""
		if not raw_value:
			return None
		try:
			return max(0.0, float(raw_value))
		except Exception:
			return None

	def _is_retryable_http_status(self, status_code: int) -> bool:
		try:
			code = int(status_code)
		except Exception:
			return False
		return code in {408, 409, 425, 429, 500, 502, 503, 504}

	def _endpoint_host(self, url: str) -> str:
		try:
			parsed = urllib.parse.urlparse(str(url or ""))
			if parsed.netloc:
				return parsed.netloc
		except Exception:
			pass
		return "unknown"

	def _format_retry_exhausted_error(
		self,
		url: str,
		last_error: Exception,
		attempts: int,
		retried: bool,
	) -> str:
		clean_error = str(last_error or "").strip() or "unknown"
		return (
			"Network request failed after "
			f"{max(1, int(attempts or 1))} attempt(s); "
			f"retried={'yes' if retried else 'no'}; "
			f"endpoint={self._endpoint_host(url)}; "
			f"last_error={clean_error}"
		)

	def _looks_like_vision_capability_error(self, status_code: int, body: str) -> bool:
		if status_code not in (400, 401, 403, 404, 415, 422):
			return False
		text = str(body or "").lower()
		capability_keywords = [
			"image",
			"vision",
			"multimodal",
			"content type",
			"unsupported",
			"not support",
			"input_image",
		]
		return any(word in text for word in capability_keywords)

	def _is_transient_network_error(self, err: Exception | None) -> bool:
		if err is None:
			return False
		text = str(err).lower()
		transient_keywords = [
			"incomplete read",
			"invalid chunk length",
			"empty response body",
			"remote closed connection",
			"unexpected_eof_while_reading",
			"eof occurred in violation of protocol",
			"network ssl error",
			"ssl",
			"tls",
			"record layer failure",
			"timed out",
			"timeout",
			"connection reset",
			"connection aborted",
			"network dns error",
			"getaddrinfo",
			"name resolution",
			"http 408",
			"http 409",
			"http 425",
			"http 429",
			"http 500",
			"http 502",
			"http 503",
			"http 504",
		]
		return any(keyword in text for keyword in transient_keywords)

	def _extract_openai_text_and_tools(self, data: dict) -> tuple[str, list[dict]]:
		content, tool_calls, _assistant_message = self._extract_openai_text_tools_and_message(data)
		return content, tool_calls

	def _extract_openai_text_tools_and_message(self, data: dict) -> tuple[str, list[dict], dict[str, Any]]:
		try:
			choices = data.get("choices") or []
			if choices:
				msg = choices[0].get("message", {})
				content_obj = msg.get("content")
				if isinstance(content_obj, list):
					parts = []
					for item in content_obj:
						if isinstance(item, dict):
							text = str(item.get("text", "") or "").strip()
							if text:
								parts.append(text)
					content = "\n".join(parts).strip()
				else:
					content = str(content_obj or "").strip()

				tool_calls = msg.get("tool_calls") or []
				# Backward compatibility: some providers may return single function_call
				# instead of tool_calls.
				if not tool_calls and isinstance(msg.get("function_call"), dict):
					fc = msg.get("function_call") or {}
					tool_calls = [
						{
							"id": "legacy_function_call_1",
							"type": "function",
							"function": {
								"name": str(fc.get("name", "") or ""),
								"arguments": str(fc.get("arguments", "{}") or "{}"),
							},
						}
					]

				assistant_message: dict[str, Any] = {"role": "assistant", "content": content, "tool_calls": tool_calls}
				if isinstance(msg, dict):
					assistant_message = {"role": "assistant"}
					if "content" in msg:
						assistant_message["content"] = msg.get("content")
					else:
						assistant_message["content"] = content
					if tool_calls:
						assistant_message["tool_calls"] = tool_calls
					for extra_key, extra_val in msg.items():
						if extra_key in {"role", "content", "tool_calls", "function_call"}:
							continue
						assistant_message[extra_key] = extra_val
				return content, tool_calls, assistant_message
		except Exception:
			pass
		fallback = json.dumps(data, ensure_ascii=False)
		return fallback, [], {"role": "assistant", "content": fallback}

	def _extract_openai_text(self, data: dict) -> str:
		try:
			choices = data.get("choices") or []
			if choices:
				msg = choices[0].get("message", {})
				return str(msg.get("content", "")).strip()
		except Exception:
			pass
		return json.dumps(data, ensure_ascii=False)

	def _extract_ollama_text(self, data: dict) -> str:
		try:
			message = data.get("message") or {}
			content = message.get("content")
			if content:
				return str(content).strip()
		except Exception:
			pass
		return json.dumps(data, ensure_ascii=False)

	def _extract_anthropic_text(self, data: dict) -> str:
		try:
			content = data.get("content") or []
			if content and isinstance(content, list):
				first = content[0]
				if isinstance(first, dict):
					text = first.get("text")
					if text:
						return str(text).strip()
		except Exception:
			pass
		return json.dumps(data, ensure_ascii=False)

	def _extract_gemini_text(self, data: dict) -> str:
		try:
			candidates = data.get("candidates") or []
			if candidates:
				parts = candidates[0].get("content", {}).get("parts", [])
				texts = [p.get("text", "") for p in parts if isinstance(p, dict)]
				joined = "\n".join(t for t in texts if t)
				if joined:
					return joined.strip()
		except Exception:
			pass
		return json.dumps(data, ensure_ascii=False)

	def _extract_model_ids(self, payload: dict, list_key: str, id_key: str) -> list[str]:
		items = payload.get(list_key) if isinstance(payload, dict) else []
		if not isinstance(items, list):
			return []
		result = []
		for item in items:
			if not isinstance(item, dict):
				continue
			value = str(item.get(id_key, "")).strip()
			if value:
				result.append(value)
		return result

	def _extract_model_ids_flexible(self, payload: object) -> list[str]:
		if isinstance(payload, list):
			return self._extract_model_ids_from_items(payload)
		if not isinstance(payload, dict):
			return []

		for list_key in ("data", "models"):
			items = payload.get(list_key)
			if isinstance(items, list):
				models = self._extract_model_ids_from_items(items)
				if models:
					return models
		return []

	def _extract_model_infos_flexible(self, payload: object) -> list[dict[str, Any]]:
		if isinstance(payload, list):
			return self._extract_model_infos_from_items(payload)
		if not isinstance(payload, dict):
			return []

		for list_key in ("data", "models"):
			items = payload.get(list_key)
			if isinstance(items, list):
				models = self._extract_model_infos_from_items(items)
				if models:
					return models
		return []

	def _extract_model_ids_from_items(self, items: list[object]) -> list[str]:
		result = []
		for item in items:
			if not isinstance(item, dict):
				continue
			for key in ("id", "name", "model"):
				value = str(item.get(key, "")).strip()
				if value:
					result.append(value)
					break
		return result

	def _extract_model_infos_from_items(self, items: list[object]) -> list[dict[str, Any]]:
		result: list[dict[str, Any]] = []
		for item in items:
			if not isinstance(item, dict):
				continue
			model_id = ""
			for key in ("id", "name", "model"):
				value = str(item.get(key, "") or "").strip()
				if value:
					model_id = value
					break
			if not model_id:
				continue
			context_window, context_source = self._extract_model_context_window(item)
			model_info: dict[str, Any] = {"id": model_id}
			if context_window > 0:
				model_info["context_window"] = context_window
				model_info["context_window_source"] = context_source
			result.append(model_info)
		return result

	def _extract_model_context_window(self, item: dict[str, Any]) -> tuple[int, str]:
		field_paths = (
			("context_length",),
			("max_context_length",),
			("max_model_len",),
			("input_token_limit",),
			("max_input_tokens",),
			("max_context_tokens",),
			("context_window",),
			("context_window_tokens",),
			("top_provider", "context_length"),
			("top_provider", "max_context_length"),
			("limits", "context_length"),
			("limits", "max_context_length"),
			("limits", "max_input_tokens"),
			("capabilities", "context_length"),
			("capabilities", "max_context_length"),
			("capabilities", "max_input_tokens"),
		)
		for path in field_paths:
			value: Any = item
			for key in path:
				if not isinstance(value, dict):
					value = None
					break
				value = value.get(key)
			tokens = self._parse_context_window_tokens(value)
			if tokens > 0:
				return tokens, ".".join(path)
		return 0, ""

	def _parse_context_window_tokens(self, value: Any) -> int:
		if value is None:
			return 0
		if isinstance(value, bool):
			return 0
		if isinstance(value, (int, float)):
			try:
				tokens = int(value)
			except Exception:
				return 0
			return tokens if tokens > 0 else 0
		text = str(value or "").strip()
		if not text:
			return 0
		clean = text.replace(",", "").replace("_", "").strip().lower()
		match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([km])?\b", clean)
		if not match:
			return 0
		try:
			number = float(match.group(1))
		except Exception:
			return 0
		unit = str(match.group(2) or "")
		if unit == "m":
			number *= 1_000_000
		elif unit == "k":
			number *= 1_000
		tokens = int(number)
		return tokens if tokens > 0 else 0

	def _as_anthropic_message(self, message: dict) -> dict:
		role = message.get("role", "user")
		content = message.get("content", "")
		if isinstance(content, list):
			blocks = content
		else:
			blocks = [{"type": "text", "text": str(content)}]
		return {"role": role, "content": blocks}

	# --- Phase 3a: 流式 SSE 支持 ---

	def chat_stream(
		self,
		base_url: str,
		api_key: str,
		model: str,
		messages: list[dict],
		tools: list[dict] | None = None,
		tool_choice: object | None = None,
		max_tokens: int | None = None,
		temperature: float | None = None,
		timeout_seconds: int | None = None,
	):
		"""流式聊天，yield ChatChunk 对象。"""
		url = self._openai_chat_url(base_url)
		payload = {
			"model": model,
			"messages": messages,
			"stream": True,
		}
		if max_tokens is not None:
			try:
				payload["max_tokens"] = max(1, int(max_tokens))
			except Exception:
				pass
		if temperature is not None:
			try:
				payload["temperature"] = float(temperature)
			except Exception:
				pass
		if tools:
			payload["tools"] = tools
		if tool_choice is not None:
			payload["tool_choice"] = tool_choice
		headers = self._build_headers(api_key)
		safe_payload = self._sanitize_json_payload(payload)
		data = json.dumps(safe_payload, ensure_ascii=False).encode("utf-8")
		timeout = self._resolve_timeout_seconds(timeout_seconds)

		request = urllib.request.Request(url, data=data, headers=headers, method="POST")
		try:
			with self._open_url(request, timeout=timeout) as resp:
				for raw_line in resp:
					line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
					if not line:
						continue
					if line.startswith("data: "):
						data_str = line[6:]
						if data_str.strip() == "[DONE]":
							return
						try:
							chunk_data = json.loads(data_str)
						except json.JSONDecodeError:
							continue
						yield ChatChunk.from_openai(chunk_data)
		except urllib.error.HTTPError as exc:
			error_body = ""
			try:
				error_body = exc.read().decode("utf-8", errors="replace")[:2000]
			except Exception:
				pass
			payload_dict = safe_payload if isinstance(safe_payload, dict) else {}
			diag = (
				f"chat_stream HTTP {exc.code}: {url}\n"
				f"request_keys={list(payload_dict.keys())}\n"
				f"model={payload_dict.get('model','')}\n"
				f"message_count={len(payload_dict.get('messages',[]))}\n"
				f"tool_count={len(payload_dict.get('tools',[]))}\n"
			)
			if error_body:
				diag += f"response_body={error_body}\n"
			try:
				sys.stderr.write(f"[chat_stream] HTTP {exc.code}  error_body={error_body[:500]}\n")
				sys.stderr.flush()
			except Exception:
				pass
			self._emit_monitor_event("chat_stream_error", {"url": url, "status": exc.code, "body": error_body[:500], "payload_keys": list(payload_dict.keys())})
			raise RuntimeError(diag + self._format_http_error(exc.code, error_body, url)) from None
		except urllib.error.URLError as exc:
			raise RuntimeError(self._format_network_url_error(exc, url=url)) from None
		except ssl.SSLError as exc:
			raise RuntimeError(self._format_network_ssl_error(str(exc), url=url)) from None
		except OSError as exc:
			detail = str(exc or "")
			if self._looks_like_ssl_transport_error(detail):
				raise RuntimeError(self._format_network_ssl_error(detail, url=url)) from None
			raise RuntimeError(f"Network error: {detail}  endpoint={url}") from None


class ChatChunk:
	"""流式聊天事件块。"""

	def __init__(
		self,
		*,
		type: str = "message",
		text_delta: str = "",
		tool_calls: list[dict] | None = None,
		finish_reason: str | None = None,
		usage: dict | None = None,
		raw: dict | None = None,
	):
		self.type = type
		self.text_delta = text_delta
		self.tool_calls = tool_calls or []
		self.finish_reason = finish_reason
		self.usage = usage
		self.raw = raw or {}

	@classmethod
	def from_openai(cls, data: dict) -> "ChatChunk":
		"""从 OpenAI SSE chunk 创建 ChatChunk。"""
		choices = data.get("choices") or []
		if not choices:
			return cls(type="message", raw=data, usage=data.get("usage"))
		choice = choices[0]
		delta = choice.get("delta") or {}
		text_delta = delta.get("content") or ""
		tool_calls = delta.get("tool_calls") or []
		finish_reason = choice.get("finish_reason")
		return cls(
			type="message",
			text_delta=text_delta,
			tool_calls=tool_calls,
			finish_reason=finish_reason,
			usage=data.get("usage"),
			raw=data,
		)
