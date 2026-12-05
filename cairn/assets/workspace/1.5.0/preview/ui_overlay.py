"""Pin the authored Everyday UI; F1 alerts are implemented in that source.

No legacy transforms or trial send controls are applied to the M1 composer.
"""
import hashlib

PIN='c16c9852ad428206cb1ec66d93e1a52633eb9821b20cdc89b5d839ec4eca2e0b'


def messaging_ui(raw):
    if hashlib.sha256(raw).hexdigest()!=PIN:
        raise ValueError('The Everyday messaging UI changed')
    return raw


def messaging_css(raw):
    return raw+b'\n.am-panel [role="alert"]{color:#fff3cf;background:#503c17;border:1px solid #d9ad4a;border-radius:8px;padding:12px 14px;line-height:1.5}.am-panel textarea{min-height:7em;width:100%}.am-reply-content{overflow-wrap:anywhere}\n'
