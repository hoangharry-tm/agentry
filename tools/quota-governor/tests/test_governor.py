import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import governor  # noqa: E402

POLICY = json.loads((pathlib.Path(__file__).resolve().parents[1] / "tiers.json").read_text())


def lvl(cur, s, w):
    return governor.next_level(cur, s, w, POLICY)


def test_escalation():
    assert lvl(0, 10, 10) == 0
    assert lvl(0, 70, 0) == 1
    assert lvl(0, 0, 60) == 1
    assert lvl(0, 85, 0) == 2
    assert lvl(1, 0, 80) == 2


def test_hysteresis_holds_then_releases():
    assert lvl(1, 65, 0) == 1      # below 70 but within 10 points: stay
    assert lvl(1, 59, 49) == 0     # clearly below: back to Plus
    assert lvl(2, 80, 0) == 2      # below 85 but above 75: stay
    assert lvl(2, 72, 0) == 1      # below 75: drop to 1 (still >= 60)
    assert lvl(2, 5, 5) == 0       # window reset: straight to 0


def routes(d):
    return {o["name"]: (o["provider"], o["model"]) for o in d["delegation.backends.model_map.options"]}


def test_desired_layers():
    d0 = governor.desired(POLICY, "manager", 0)
    d2 = governor.desired(POLICY, "manager", 2)
    assert d0["model.provider"] == "openai-codex" and d0["delegation.backend"] == "model_map"
    assert d0["delegation.backends.model_map.default"] == "fast"
    assert {p for p, _ in routes(d0).values()} == {"openai-codex"}
    assert d2["model.provider"] == "openrouter"
    assert {p for p, _ in routes(d2).values()} == {"openrouter"}
    assert governor.desired(POLICY, "exec", 2)["model.provider"] == "openai-codex"


def test_level1_sheds_only_cheap_routes():
    r = routes(governor.desired(POLICY, "writer", 1))
    assert r["fast"][0] == r["standard"][0] == "openrouter"
    assert r["deep"] == ("openai-codex", "gpt-6.2-sol")
    assert [o["name"] for o in governor.desired(POLICY, "exec", 1)["delegation.backends.model_map.options"]] == \
        POLICY["route_order"]


def test_base_url_moves_with_provider():
    """A provider switch must also switch model.base_url: Hermes keeps the old one, and an
    OpenRouter key sent to the ChatGPT codex endpoint fails with 401 api_key_not_supported."""
    expected = {"openai-codex": "chatgpt.com/backend-api/codex", "openrouter": "openrouter.ai/api/v1"}
    for tier in POLICY["tiers"]:
        for level in (0, 1, 2):
            d = governor.desired(POLICY, tier, level)
            assert expected[d["model.provider"]] in d["model.base_url"], (tier, level)


def test_aux_tasks_follow_level_without_base_url():
    """Side tasks run on luna/codex at level 0 and shed to OpenRouter at level 1; never set
    auxiliary.*.base_url (it would override the provider and pin the codex endpoint)."""
    assert POLICY["aux_tasks"]
    for tier in POLICY["tiers"]:
        for level, prov, model in ((0, "openai-codex", "gpt-6-luna"),
                                   (1, "openrouter", "deepseek/deepseek-v4.1-flash-1017"),
                                   (2, "openrouter", "deepseek/deepseek-v4.1-flash-1017")):
            d = governor.desired(POLICY, tier, level)
            for task in POLICY["aux_tasks"]:
                assert d[f"auxiliary.{task}.provider"] == prov, (tier, level, task)
                assert d[f"auxiliary.{task}.model"] == model, (tier, level, task)
            assert not [k for k in d if k.startswith("auxiliary.") and k.endswith("base_url")]


def test_aux_keys_not_in_config_sets():
    """Governor-owned keys must not be set by deploy (it would fight the governor every deploy)."""
    root = pathlib.Path(__file__).resolve().parents[3] / "profiles"
    owned = {f"auxiliary.{t}.{k}" for t in POLICY["aux_tasks"] for k in ("provider", "model", "base_url")}
    for f in root.glob("**/config.sets"):
        keys = {l.split("=")[0].strip() for l in f.read_text().splitlines() if "=" in l and not l.lstrip().startswith("#")}
        assert not keys & owned, (f, keys & owned)


# --- burn-rate leveling -------------------------------------------------------------------------
from datetime import datetime, timedelta, timezone  # noqa: E402

NOW = datetime(2026, 11, 25, 20, 0, tzinfo=timezone.utc)
RESET = (NOW + timedelta(hours=3)).isoformat()


def hist(minutes_ago, session, resets=RESET):
    return {"ts": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "session": session, "resets_at": resets}


def burn(s, history, resets=RESET):
    return governor.burn_state(POLICY, s, resets, history, NOW)


def test_fast_burn_at_45_sheds_to_l1():
    rate, proj, _ = burn(45, [hist(30, 25)])          # 40%/h, 3h left -> 165
    assert round(rate) == 40 and proj >= 130
    assert lvl(0, 45, 0) == 0                          # thresholds alone: no shed
    assert governor.next_level(0, 45, 0, POLICY, proj) == 1


def test_fast_burn_at_65_sheds_to_l2():
    _, proj, _ = burn(65, [hist(30, 45)])             # 40%/h -> 185
    assert governor.next_level(0, 65, 0, POLICY, proj) == 2


def test_burn_needs_minimum_session():
    _, proj, _ = burn(30, [hist(30, 10)])             # steep but only 30% used
    assert governor.next_level(0, 30, 0, POLICY, proj) == 0


def test_slow_burn_at_75_follows_thresholds():
    rate, proj, _ = burn(75, [hist(60, 74)])          # 1%/h -> 78
    assert proj < 85
    assert governor.next_level(0, 75, 0, POLICY, proj) == 1   # plain threshold (70)
    assert governor.next_level(0, 60, 0, POLICY, 70) == 0     # no burn floor, below threshold


def test_window_reset_discards_history():
    _, proj, new_hist = burn(3, [hist(20, 95)])       # session fell: old window
    assert proj is None and len(new_hist) == 1
    _, proj, new_hist = burn(50, [hist(20, 10, resets=(NOW - timedelta(hours=2)).isoformat())])  # reset time moved
    assert proj is None and len(new_hist) == 1


def test_too_short_span_and_old_history_ignored():
    assert burn(50, [hist(5, 20)])[0] is None
    assert burn(50, [hist(120, 10)])[0] is None


def test_no_flapping_burn_hold_and_release():
    # burn put us at L1; session 45, projected still high: hold
    assert governor.next_level(1, 45, 0, POLICY, 120) == 1
    assert governor.next_level(1, 45, 0, POLICY, 90) == 1     # >= 85: hold
    assert governor.next_level(1, 45, 0, POLICY, 84) == 0     # < 85: release
    # L2 by burn at session 65 holds until projected < 85, then falls to the threshold-based level
    assert governor.next_level(2, 65, 0, POLICY, 100) == 2
    assert governor.next_level(2, 65, 0, POLICY, 80) == 1     # then the 70-threshold hysteresis band holds L1
    # without burn data (usage unknown projection) behaviour is unchanged
    assert governor.next_level(1, 45, 0, POLICY, None) == 0


def test_burn_never_lowers_threshold_level():
    assert governor.next_level(0, 90, 0, POLICY, 0) == 2


def test_scout_is_manager_tier_and_governor_leaves_agent_effort():
    assert POLICY["profiles"]["career-scout"] == "manager"
    keys = governor.desired(POLICY, "manager", 2).keys()
    assert not any(k.startswith("agent.") for k in keys)
