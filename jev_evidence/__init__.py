"""jev_evidence - JEV実プレイをstrategy.py改善へつなぐ証拠記録ライブラリ (PR-0/PR-1).

PR-0: command-spy / stage fixture / 基準版固定
PR-1: schema / bundle / collector (mockのみ、既定off)

本パッケージは production 経路を変更しません。
"""
from __future__ import annotations

__version__ = "0.1.0"

# PR-1 feature flag: 既定 off。JEV証拠収集を有効にするには JEV_EVIDENCE_ENABLED=1 を設定。
JEV_EVIDENCE_ENABLED = False

# PR-0 modules
from .command_spy import (
    CommandSpy,
    CommandFileSpy,
    spy_commands,
    extract_jev_command,
)
from .stage_fixture import (
    StageFixture,
    VALID_PHASES,
    move_fixture,
    gameover_fixture,
    stop_fixture,
    all_phases,
    identity_fixture,
    state_fixture,
    game_state_fixture,
)
from .baseline import (
    BaselineVersion,
    compute_strategy_hash,
    short_hash,
    fix_baseline,
    load_baseline,
    save_baseline,
    verify_baseline,
    baseline_env_var_name,
    get_baseline_from_env,
    set_baseline_in_env,
)

# PR-1 modules
from .schema import (
    EVIDENCE_SCHEMA_VERSION,
    EVENT_TYPES,
    EVENT_SCHEMA,
    DECISION_PAYLOAD_SCHEMA,
    GAME_EVENT_PAYLOAD_SCHEMA,
    MANIFEST_SCHEMA,
    REPORT_SCHEMA,
    SCHEMAS,
    get_schema,
    validate_event,
)
from .bundle import (
    BundleManifest,
    create_bundle,
    extract_bundle,
    verify_bundle,
    iter_bundle_files,
    bundle_to_json,
)
from .collector import (
    CollectorConfig,
    CollectionStats,
    EvidenceCollector,
    collect_evidence,
    create_collector,
    load_run_evidence,
)

__all__ = [
    "__version__",
    "JEV_EVIDENCE_ENABLED",
    # PR-0
    "CommandSpy",
    "CommandFileSpy",
    "spy_commands",
    "extract_jev_command",
    "StageFixture",
    "VALID_PHASES",
    "move_fixture",
    "gameover_fixture",
    "stop_fixture",
    "all_phases",
    "identity_fixture",
    "state_fixture",
    "game_state_fixture",
    "BaselineVersion",
    "compute_strategy_hash",
    "short_hash",
    "fix_baseline",
    "load_baseline",
    "save_baseline",
    "verify_baseline",
    "baseline_env_var_name",
    "get_baseline_from_env",
    "set_baseline_in_env",
    # PR-1
    "EVIDENCE_SCHEMA_VERSION",
    "EVENT_TYPES",
    "EVENT_SCHEMA",
    "DECISION_PAYLOAD_SCHEMA",
    "GAME_EVENT_PAYLOAD_SCHEMA",
    "MANIFEST_SCHEMA",
    "REPORT_SCHEMA",
    "SCHEMAS",
    "get_schema",
    "validate_event",
    "BundleManifest",
    "create_bundle",
    "extract_bundle",
    "verify_bundle",
    "iter_bundle_files",
    "bundle_to_json",
    "CollectorConfig",
    "CollectionStats",
    "EvidenceCollector",
    "collect_evidence",
    "create_collector",
    "load_run_evidence",
]