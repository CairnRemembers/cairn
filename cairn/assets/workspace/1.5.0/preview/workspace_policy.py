"""Closed M2B config policy; presence never grants runtime authority.

Setup/adoption must independently admit this entire value. The existing M1
admission rejects the added key until that separately reviewed wiring exists.
"""
import json
import copy

POLICY = {
    'schema': 'ade-workspace-features/1',
    'rooms': 'shared_fixed_native_seats',
    'fifo': 'one_unresolved_per_recipient',
    'request_schema': 'ade-message-request/2',
    'counterpart_context': 'next_owner_send_same_room_completed_both',
    'images': {'formats': ['image/png', 'image/jpeg', 'image/webp'],
               'count': 4, 'each_bytes': 5*1024*1024, 'message_bytes': 10*1024*1024,
               'retained_bytes': 100*1024*1024, 'max_side': 16384, 'max_pixels': 40000000,
               'route': 'verified_local_file_reference'},
}

HYBRID_POLICY = {**copy.deepcopy(POLICY),
    'schema': 'ade-workspace-features/2',
    'rooms': 'native_chat_per_slot',
    'fifo': 'one_unresolved_per_slot',
    'request_schema': 'ade-message-request/3',
    'counterpart_context': 'next_owner_send_same_room_completed_shared_slots',
    'behavior': 'blank_by_default_explicit_slot_snapshot',
    'memory': 'off_by_default_enrolled_preview_frozen_at_save',
}


def version(config):
    """Closed version routing; the legacy enabled() contract stays unchanged."""
    if config.get('schema') == 'ade-local-messaging/2':
        if json.dumps(config.get('workspace_features'), sort_keys=True, allow_nan=False) != json.dumps(HYBRID_POLICY, sort_keys=True):
            raise ValueError('Unsupported hybrid workspace feature policy.')
        return 3
    if config.get('schema') != 'ade-local-messaging/1':
        raise ValueError('Unsupported messaging configuration.')
    return 2 if enabled(config) else 1


def enabled(config):
    if 'workspace_features' not in config:
        return False
    # Canonical comparison distinguishes bool/int, rejects extra fields and
    # keeps unknown future policy versions from weakening an admitted setup.
    if json.dumps(config['workspace_features'], sort_keys=True, allow_nan=False) != json.dumps(POLICY, sort_keys=True):
        raise ValueError('Unsupported workspace feature policy.')
    return True
