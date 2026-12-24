"""Cloudflare stored-key Gemini client. Shell variables take precedence over .env."""
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime

ACCOUNT_ID = 'def31e2cf1530789c604bdaa2abbfcf1'
MODEL = 'google-ai-studio/gemini-3.1-pro-preview'
ENV_FILE = Path(__file__).resolve().parents[1] / '.env'


def load_environment():
    if not ENV_FILE.is_file():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        raise ValueError('Reading .env requires: python -m pip install python-dotenv==1.1.0') from None
    load_dotenv(ENV_FILE, override=False, interpolate=False, encoding='utf-8-sig')


class AuthorizationError(RuntimeError):
    pass


class RateLimitError(RuntimeError):
    def __init__(self,retry_after,scope='unknown'):
        self.retry_after=retry_after;self.scope=scope
        super().__init__(f'Gateway HTTP 429; quota_scope={scope}; retry_after_seconds={retry_after:g}. Review paused; reuse the cache when quota is available.')


def retry_delay(headers,fallback,now=None):
    value=headers.get('Retry-After','').strip()
    try:return max(0,float(value))
    except ValueError:pass
    try:
        date=parsedate_to_datetime(value)
        if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
        return max(0,(date-(now or datetime.now(timezone.utc))).total_seconds())
    except (ValueError,TypeError,OverflowError):return fallback


def configure(args):
    load_environment()
    args.base_url = args.base_url or os.environ.get('LLM_BASE_URL')
    args.model = args.model or os.environ.get('LLM_MODEL')
    args.provider = getattr(args, 'provider', 'cloudflare')
    if args.provider == 'cloudflare':
        account = os.environ.get('CLOUDFLARE_ACCOUNT_ID', ACCOUNT_ID)
        args.base_url = args.base_url or f'https://gateway.ai.cloudflare.com/v1/{account}/gemini/compat'
        args.model = args.model or MODEL
        url = urlsplit(args.base_url)
        if (url.scheme != 'https' or url.netloc != 'gateway.ai.cloudflare.com'
                or url.path != f'/v1/{account}/gemini/compat' or url.query or url.fragment):
            raise ValueError('Cloudflare URL must match the configured account and gemini gateway')
        required = 'CF_AIG_TOKEN'
    else:
        required = 'LLM_API_KEY'
    if not args.prepare_only and not (args.model and args.base_url and os.environ.get(required)):
        raise ValueError(f'Set {required} in the repository .env or your shell (and model/base URL for provider=openai)')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the gateway credential to another URL.
        return None


def complete(prompt, payload, args):
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json',
               'User-Agent': 'SweRank-Case3-Recovery/2.0'}
    if args.provider == 'cloudflare':
        headers['cf-aig-authorization'] = 'Bearer ' + os.environ['CF_AIG_TOKEN']
    else:
        headers['Authorization'] = 'Bearer ' + os.environ['LLM_API_KEY']
    body = json.dumps({
        'model': args.model,
        'messages': [{'role': 'system', 'content': prompt},
                     {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
        'response_format': {'type': 'json_object'},
    }).encode('utf-8')
    request = urllib.request.Request(args.base_url.rstrip('/') + '/chat/completions', data=body, headers=headers)
    opener = urllib.request.build_opener(NoRedirect())
    for attempt in range(5):
        try:
            with opener.open(request, timeout=180) as response:
                raw = json.load(response)
            content = raw['choices'][0]['message']['content']
            # Gemini sometimes wraps JSON in a Markdown fence despite JSON mode.
            if content.strip().startswith('```'):
                content = '\n'.join(content.strip().splitlines()[1:-1])
            answer = json.loads(content)
            # Some Gemini compat responses return the review array directly.
            # Normalize only its envelope; every record still passes validation.
            if isinstance(answer, list) and 'candidates' in payload:
                answer = {'reviews': answer}
            elif (isinstance(answer,list) and 'paths' in payload and len(answer)==1
                    and isinstance(answer[0],dict) and 'selected_id' in answer[0]):
                answer = answer[0]
            if not isinstance(answer, dict):
                raise ValueError('Expected a JSON object')
            return answer
        except urllib.error.HTTPError as error:
            status=error.code;headers=error.headers
            # Inspect quota scope locally; never log provider bodies or credentials.
            detail=error.read(8192).decode('utf8',errors='replace').lower() if status==429 and error.fp is not None else ''
            error.close()
            if status in (401,403):
                raise AuthorizationError(f'Gateway HTTP {status}; check CF_AIG_TOKEN and gateway permissions') from None
            if status==429:
                delay=retry_delay(headers,min(60,15*2**attempt))
                scope='day' if any(marker in detail for marker in ('per_day','perday','per day','daily')) else 'unknown'
                if scope=='day' or delay>60 or attempt==4:raise RateLimitError(delay,scope) from None
                time.sleep(delay);continue
            if status not in (408,500,502,503,504) or attempt==4:
                raise RuntimeError(f'Gateway HTTP {status}; check permissions/model or retry later') from None
            time.sleep(min(60,retry_delay(headers,2**(attempt+1))))
        except (TimeoutError, urllib.error.URLError, json.JSONDecodeError):
            if attempt == 4:
                raise RuntimeError('Gateway timeout, connection failure or invalid JSON after 5 attempts') from None
            time.sleep(2 ** (attempt + 1))
