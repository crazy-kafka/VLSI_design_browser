"""Short module-label naming heuristic (pure strings)."""
from vlsi_viewer.module_labels import module_labels


def test_unique_leaves_use_the_leaf_name_only():
    labels = module_labels(["CPU_CLUSTER/core_0/lsu",
                            "CPU_CLUSTER/core_0/ifu/bpu/tage"])
    assert labels["CPU_CLUSTER/core_0/lsu"] == "lsu"
    assert labels["CPU_CLUSTER/core_0/ifu/bpu/tage"] == "tage"


def test_duplicate_leaves_grow_toward_the_root_until_unique():
    paths = ["CPU_CLUSTER/core_0/iex", "CPU_CLUSTER/core_1/iex",
             "CPU_CLUSTER/core_0/lsu"]
    labels = module_labels(paths)
    assert labels["CPU_CLUSTER/core_0/iex"] == "core_0/iex"
    assert labels["CPU_CLUSTER/core_1/iex"] == "core_1/iex"
    assert labels["CPU_CLUSTER/core_0/lsu"] == "lsu"


def test_deep_identical_paths_are_middle_elided_keeping_context_and_leaf():
    paths = ["CPU_CLUSTER/core_0/ifu/ifetch/icache",
             "CPU_CLUSTER/core_1/ifu/ifetch/icache"]
    labels = module_labels(paths, max_chars=20)
    assert labels["CPU_CLUSTER/core_0/ifu/ifetch/icache"] == "core_0/…/icache"
    assert labels["CPU_CLUSTER/core_1/ifu/ifetch/icache"] == "core_1/…/icache"


def test_long_single_segment_and_unicode_names_are_never_empty():
    long_name = "very_long_module_name_with_many_parts"
    labels = module_labels([f"TOP/{long_name}"], max_chars=12)
    out = labels[f"TOP/{long_name}"]
    assert "…" in out and len(out) <= 12 and out
    uni = "TOP/数据处理模块_非常长_的名字"
    uout = module_labels([uni], max_chars=10)[uni]
    assert uout and len(uout) <= 10 and "…" in uout


def test_per_path_budgets_and_arithmetic_on_initial_ambiguity():
    paths = ["TOP/core_0/ifu", "TOP/core_1/ifu"]
    labels = module_labels(paths, max_chars={
        paths[0]: 10, paths[1]: 10})
    assert labels[paths[0]] == "core_0/ifu"
    assert labels[paths[1]] == "core_1/ifu"


def test_root_single_segment_empty_and_trailing_slash_inputs():
    labels = module_labels(["TOP", "/TOP/", "TOP/a/", "", "   "])
    assert labels == {"TOP": "TOP", "TOP/a": "a"}


def test_colliding_labels_are_retried_then_suppressed_not_ambiguous():
    paths = ["TOP/core_0/x", "TOP/core_1/x"]
    # At three characters both collapse to "x" and cannot be disambiguated.
    assert module_labels(paths, max_chars=3) == {}
    # A budget that fits the unique suffix keeps both distinct.
    labels = module_labels(paths, max_chars=8)
    assert labels[paths[0]] != labels[paths[1]]


def test_mixed_depth_collision_does_not_leave_the_survivor_ambiguous():
    paths = ["TOP/a/foo", "TOP/b/c/foo"]
    # At three characters both only fit the leaf; suppressing the shallower
    # path must not let the deeper one keep that same colliding label.
    assert module_labels(paths, max_chars=3) == {}
    # With room for the parent segment both grow to distinct labels.
    labels = module_labels(paths, max_chars=6)
    assert labels == {paths[0]: "a/foo", paths[1]: "c/foo"}
