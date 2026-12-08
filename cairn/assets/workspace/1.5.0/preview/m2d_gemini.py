"""Documented Gemini/agy stream evidence, never permission or capture authority.

Contracts: https://geminicli.com/docs/cli/headless/ and
https://antigravity.google/docs/cli/headless/ (checked 2026-12-01).
The gemini parser is wired by m2c_managed for Everyday native turns. agy parsing
also supports the constrained Everyday agy launcher. Transport output is explicitly
capture-unverified and cannot satisfy sealed m2c_runtime.reconcile.
"""
from pathlib import Path

from m2c_admission import need, identifier

MAX_REPLY = 32768


class Stream:
    def __init__(self, driver, native_id, cwd, on_identity):
        need(driver in ('gemini', 'agy') and callable(on_identity))
        if native_id is not None: identifier(native_id)
        self.driver, self.native_id, self.cwd = driver, native_id, Path(cwd)
        self.on_identity = on_identity
        self.identity_seen = False
        self.terminal = None
        self.failed = False
        self.reply = ''
        self.denied = False

    def _identity(self, value):
        emitted = identifier(value)
        need(not self.identity_seen and self.native_id in (None, emitted),
             'Gemini native session identity changed.')
        self.on_identity(emitted)  # durable native-ID binding precedes acceptance
        self.native_id, self.identity_seen = emitted, True

    def _text(self, text, *, append):
        need(type(text) is str, 'Malformed Gemini assistant text.')
        value = self.reply + text if append else text
        need(len(value.encode('utf-8')) <= MAX_REPLY, 'Gemini reply exceeds its bound.')
        self.reply = value

    def row(self, value):
        try: return self._row(value)
        except Exception:
            self.failed = True
            raise

    def _row(self, value):
        need(type(value) is dict and self.terminal is None, 'Gemini terminal order changed.')
        kind = value.get('type') if self.driver == 'gemini' else value.get('event')
        need(type(kind) is str, 'Malformed Gemini stream event.')
        if kind == 'init':
            if self.driver == 'agy':
                init = value.get('init')
                need(type(init) is dict and type(init.get('cwd')) is str
                     and Path(init['cwd']) == self.cwd, 'Gemini workspace differs.')
            self._identity(value.get('session_id' if self.driver == 'gemini' else 'conversation_id'))
            return 'thinking'
        need(self.identity_seen, 'Gemini event preceded session identity.')
        if kind == 'error':
            self.failed = True
            return None
        if self.driver == 'gemini':
            if kind == 'message':
                if value.get('role') == 'assistant':
                    # stream-json emits incremental assistant chunks; an
                    # unsupported aggregate form is never silently duplicated.
                    need(value.get('delta') is True, 'Unsupported Gemini message form.')
                    self._text(value.get('content'), append=True)
                else:
                    need(value.get('role') == 'user', 'Unknown Gemini message role.')
                return None
            if kind == 'tool_use': return 'using_tool'
            if kind == 'tool_result': return None
            if kind == 'result':
                self.terminal = 'result'
                self.failed |= value.get('status') != 'success' or bool(value.get('error'))
                return None
        else:
            if kind == 'step_update':
                step = value.get('step_update')
                need(type(step) is dict and step.get('conversation_id') == self.native_id,
                     'Gemini step identity changed.')
                # A failed tool (missing file, denied command) is not a failed
                # turn: agy 1.5.25 reports ERROR and the model continues. Only
                # the later result decides the outcome.
                failed_tool = step.get('state') == 'ERROR' and step.get('step_type') == 'tool'
                need(type(step.get('step_index')) is int and step['step_index'] >= 0
                     and (step.get('state') in ('ACTIVE', 'DONE') or failed_tool), 'Malformed Gemini step.')
                # Final text comes solely from result.response. Tool output,
                # thinking and partial deltas are never treated as a final.
                return 'using_tool' if step.get('step_type') == 'tool' else None
            if kind == 'result':
                result = value.get('result')
                need(type(result) is dict and result.get('conversation_id') == self.native_id,
                     'Gemini result identity changed.')
                self.terminal = 'result'
                # Evidence that headless agy refused a permission. It explains an
                # empty answer; it never grants or retries the action.
                denied = result.get('denied_actions')
                self.denied = type(denied) is list and bool(denied)
                self.failed |= result.get('status') != 'SUCCESS' or bool(result.get('error'))
                if not self.failed:
                    response = result.get('response')
                    # A successful permission-stop can omit final text. Admit
                    # only this narrow empty form; all other text stays typed.
                    if response is None and self.denied:
                        response = ''
                    self._text(response, append=False)
                return None
        need(False, 'Unsupported Gemini stream event.')

    def receipt(self, exit_code):
        return {'state': 'TURN_FINISHED' if exit_code == 0 and self.identity_seen
                and self.terminal and not self.failed and self.reply.strip() else 'DELIVERY_UNKNOWN',
                'native_id': self.native_id, 'capture_verified': False}
