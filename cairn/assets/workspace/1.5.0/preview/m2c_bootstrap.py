"""Construct slot services only inside the sealed, reserved Everyday child.

This module performs no schema adoption, native launch or implicit enrollment.
Unavailable linked helper registrations remain unavailable, never inferred.
"""
from m2c_admission import need
from m2c_catalog import NativeCatalog
from m2c_config_store import HybridTeamSetupStore
from m2c_native_sources import Reader
from m2c_linked import CodexQueue
from m2c_runtime import Runtime
from m2c_http import Service
from image_storage import Store
from claude_capture_receipt import Reader as ClaudeCapture
from m2b_admission import capture_config


def construct(seal, setup, app, http, guard):
    from everyday_control import Lifecycle
    need(setup.value['schema']=='ade-everyday-setup/3'
         and type(app.everyday) is Lifecycle and app.everyday.phase=='STARTING'
         and app.everyday.guard is guard and app.request_v3 is True,
         'Hybrid services require the reserved setup/3 child.')
    guard('startup')
    catalog=NativeCatalog(setup,guard)
    config=HybridTeamSetupStore(seal.data_root,catalog=catalog)
    from m2c_watch import Helpers
    helpers=Helpers(seal,setup,catalog,config,app.everyday)
    binaries=setup.value['hybrid']['binaries']
    claude=ClaudeCapture(capture_config(setup.value))
    def codex_capture(binding,key,text):
        need(app.capture is not None,'Owner capture has not been activated.')
        return app.capture.reply_receipt(binding,key,text)
    captures={provider:Reader(provider,catalog.sources,capture,app.maintenance,setup.value['vault']['path'],
                             linked_command=helpers.capture_command if provider=='claude' else None)
              for provider,capture in (('claude',claude),('codex',codex_capture))}
    linked={}
    linked['claude_file_inbox']=helpers
    linked['gemini_file_inbox']=helpers
    if 'gemini' in setup.value['hybrid']:
        from pathlib import Path
        from gemini_capture_receipt import Reader as GeminiCapture, CONTRACT, PINS
        from gemini_adapter import Reader as GeminiReader
        capture=GeminiCapture({'contract':CONTRACT,'pins':PINS,'account':'Gemini',
            'source_root':str(Path(setup.value['external']['writer']['path']).parent.parent)})
        captures['gemini']=GeminiReader(setup.value['vault']['path'],capture,app.maintenance,
            catalog.verify_binding,linked_command=helpers.capture_command)
    if 'codex' in binaries:
        linked['codex_queue']=CodexQueue(binaries['codex'],catalog.verify_binding)
    memory=None
    if 'memory' in setup.value['hybrid']:
        from real_context import Application
        from m2c_context import Enrolled, Previews
        enrollment=setup.value['hybrid']['memory']
        reader=Enrolled(Application(enrollment['path'],setup.value['vault']['path'],
            runtime={k:setup.value['external']['python'][k] for k in ('path','sha256')}),
            config.slots,enrollment['bindings'],guard)
        memory=Previews(config.slots,reader.retrieve,reader.recheck)
    hybrid=Runtime(app.db,config,guard=guard,binaries=binaries,linked=linked,captures=captures,
        lifecycle=app.everyday,collaboration_id=app.collaboration_id,
        image_store=Store(seal.data_root/'attachments'),memory=memory)
    service=Service(config,boundary=http.everyday_boundary,lifecycle=app.everyday,
        context_preview=memory.create if memory is not None else None,
        seat_identity={'provider':'owner','account':setup.value['recipient']['account'],
                       'collaboration_id':app.collaboration_id})
    guard('startup')
    app.hybrid=hybrid
    hybrid.helpers=helpers
    service.helpers=helpers
    http.m2c_config=service
    return hybrid
