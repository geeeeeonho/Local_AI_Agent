"""Regression tests for the five-role / three-level model picker."""
import json
import unittest

from launcher.models import model_catalog as catalog, model_roles as roles
from services.models.service import ModelService
from tools.verify_model_catalog import check

SC117 = "hf.co/SC117/gemma-4-12B-it-heretic-QAT-GGUF:UD-Q4_K_XL"
ABLITERIX = "hf.co/mradermacher/gemma-4-12B-it-abliterix-GGUF:Q6_K"
ABLITERIX_Q8 = "hf.co/mradermacher/gemma-4-12B-it-abliterix-GGUF:Q8_0"
TREVOR = "hf.co/TrevorJS/gemma-4-12B-it-uncensored-GGUF:Q8_0"
RETIRED_Q4 = "hf.co/TrevorJS/gemma-4-12B-it-uncensored-GGUF:Q4_K_M"
HIGH = "prutser/gemma-4-26B-A4B-it-ara-abliterated:Q4_K_S"
QWEN_VL = "huihui_ai/qwen3-vl-abliterated:8b"
FALLBACK = "huihui_ai/qwen3-abliterated:8b"
RETIRED = (RETIRED_Q4, ABLITERIX_Q8, TREVOR)


class ModelTierVisibilityTests(unittest.TestCase):
    def test_uncensored_three_levels_preserve_high_and_fallback(self):
        tiers = roles.TIERS["uncensored"]
        self.assertEqual(len(tiers), 3)
        self.assertEqual(tiers[0]["primary"], HIGH)
        self.assertEqual(tiers[1]["primary"], ABLITERIX)
        self.assertEqual(tiers[2]["primary"], SC117)
        self.assertEqual(tiers[2]["alts"], [QWEN_VL, FALLBACK])
        self.assertTrue(catalog.by_tag()[QWEN_VL].vision)
        self.assertEqual(catalog.level_of(QWEN_VL), "low")
        for tier in tiers:
            for retired in RETIRED:
                self.assertNotIn(retired, [tier["primary"]] + tier["alts"])

    def test_levels_follow_gpu_class_memory(self):
        # 하 ≤7GB (8GB card), 중 ≤13GB (12-16GB card), by resident memory.
        self.assertEqual(catalog.level_of(ABLITERIX), "mid")
        self.assertEqual(catalog.level_of(SC117), "low")
        self.assertEqual(catalog.level_of(7.0), "low")
        self.assertEqual(catalog.level_of(7.1), "mid")
        self.assertEqual(catalog.by_tag()[SC117].memory_gb, 6.7)
        self.assertEqual(catalog.by_tag()[ABLITERIX].memory_gb, 9.8)

    def test_middle_primary_is_installable_and_recommended(self):
        entry = catalog.by_tag()[ABLITERIX]
        self.assertTrue(entry.uncensored)
        self.assertIn(ABLITERIX, catalog.core_tags())
        self.assertIn(ABLITERIX, catalog.recommended_for(20.0))
        self.assertIn(ABLITERIX, catalog.plan_by_level(20.0)["mid"])
        # The low tier is installed only on request, like every low model.
        self.assertIn(SC117, catalog.catalog_tags())
        self.assertNotIn(SC117, catalog.recommended_for(20.0))
        for retired in RETIRED:
            self.assertIsNone(catalog.level_of(retired))
            self.assertNotIn(retired, catalog.catalog_tags())
            self.assertNotIn(retired, catalog.recommended_for(20.0))

    def test_runtime_chooses_abliterix_when_it_fits(self):
        actual = roles.resolve_ladder(
            "uncensored", free_gb=15.0, installed={SC117, ABLITERIX, FALLBACK})
        self.assertEqual(actual, ABLITERIX)

    def test_sc117_takes_over_on_an_8gb_class_budget(self):
        actual = roles.resolve_ladder(
            "uncensored", free_gb=8.0, installed={SC117, ABLITERIX, FALLBACK})
        self.assertEqual(actual, SC117)

    def test_qwen_fallback_when_neither_gemma_fits(self):
        selected = roles.resolve_ladder(
            "uncensored", free_gb=6.5,
            installed={SC117, ABLITERIX, RETIRED_Q4, FALLBACK})
        self.assertEqual(selected, FALLBACK)

    def test_catalog_reports_roles_and_their_three_tiers(self):
        service = object.__new__(ModelService)
        view = service.catalog(installed=set(), budget_gb=20.0)
        groups = {group["key"]: group for group in view["role_tiers"]}
        self.assertEqual(set(groups), set(roles.TIERS))
        for key, group in groups.items():
            self.assertEqual(len(group["tiers"]), 3, key)
            self.assertEqual(
                [tier["level_label"] for tier in group["tiers"]],
                ["상", "중", "하"], key)
        uncensored = groups["uncensored"]["tiers"]
        self.assertEqual(uncensored[0]["primary"], HIGH)
        self.assertEqual(uncensored[1]["primary"], ABLITERIX)
        self.assertEqual(uncensored[2]["primary"], SC117)
        self.assertIn(FALLBACK, uncensored[2]["alts"])

    def test_current_stack_marks_recommended_and_optional(self):
        service = object.__new__(ModelService)
        view = service.current_stack(
            free_gb=15.0, installed={SC117, ABLITERIX, FALLBACK})
        group = next(r for r in view["roles"] if r["name"] == "uncensored")
        self.assertEqual(group["chosen"], ABLITERIX)
        self.assertTrue(group["on_disk"])
        middle = next(r for r in group["ladder"] if r["tag"] == ABLITERIX)
        low = next(r for r in group["ladder"] if r["tag"] == SC117)
        fallback = next(r for r in group["ladder"] if r["tag"] == FALLBACK)
        self.assertEqual(middle["level_label"], "중")
        self.assertEqual(low["level_label"], "하")
        self.assertTrue(middle["is_primary"])
        self.assertTrue(low["is_primary"])
        self.assertFalse(fallback["is_primary"])

    def test_retired_models_if_installed_remain_manageable_but_not_recommended(self):
        service = object.__new__(ModelService)
        retired = set(RETIRED)
        view = service.catalog(installed=retired, budget_gb=20.0)
        for tag in retired:
            self.assertIn(tag, view["extra_installed"])
            self.assertNotIn(tag, view["recommended"])
            self.assertNotIn(tag, [item["tag"] for item in view["models"]])
        self.assertIn(ABLITERIX, view["recommended"])


class _FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


class _FakeOpener:
    def __init__(self, entries):
        self.entries = entries
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        return _FakeResponse(json.dumps(self.entries).encode("utf-8"))


class HuggingFaceCatalogVerificationTests(unittest.TestCase):
    def test_hf_tag_uses_gguf_file_listing_instead_of_ollama_registry(self):
        fake = _FakeOpener([{
            "path": "gemma-4-12B-it-uncensored-Q8_0.gguf",
            "size": 12700000000,
            "type": "file",
        }])
        result = check(TREVOR, 12.7, opener=fake)
        self.assertTrue(result.exists)
        self.assertIsNotNone(result.actual_gb)
        self.assertIn("/api/models/TrevorJS/gemma-4-12B-it-uncensored-GGUF/tree/main",
                      fake.urls[0])
        self.assertNotIn("registry.ollama.ai", fake.urls[0])

    def test_hf_tag_accepts_dot_separated_quantization_file(self):
        fake = _FakeOpener([
            {"path": "gemma-4-12B-it-abliterix.Q6_K.gguf", "size": 9800000000},
            {"path": "gemma-4-12B-it-abliterix.Q8_0.gguf", "size": 12700000000},
        ])
        result = check(ABLITERIX, 9.8, opener=fake)
        self.assertTrue(result.exists)
        self.assertAlmostEqual(result.actual_gb, 9.8 * 1e9 / (1024 ** 3), places=1)
        self.assertIn("/api/models/mradermacher/gemma-4-12B-it-abliterix-GGUF/tree/main",
                      fake.urls[0])

    def test_missing_quantization_is_not_mistaken_for_a_valid_model(self):
        fake = _FakeOpener([{"path": "model-Q4_K_M.gguf", "size": 7400000000}])
        self.assertFalse(check(TREVOR, 12.7, opener=fake).exists)


if __name__ == "__main__":
    unittest.main()
