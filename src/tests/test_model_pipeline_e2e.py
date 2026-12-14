"""`python -m launcher.models` 목록 출력이 카탈로그와 어긋나지 않는가.

예전 이 파일의 설치기 경유 e2e(installer.steps.model · model_select_gui)는
모델 관리가 Models 화면으로 합쳐지며(751b30d) 그 모듈과 함께 사라졌다.
저장소 색인과 역할 선택은 test_model_index*.py 와 test_model_catalog_*.py 가
현재 API 로 검증한다.
"""
import unittest

from launcher.models import model_catalog as catalog


class ListCommandTests(unittest.TestCase):
    """`python -m launcher.models` 가 카탈로그에서 직접 목록을 찍는다.

    문서에 표를 베껴 두면 카탈로그와 갈라진다. 목록이 필요하면 이걸 찍는다.
    """

    def _run(self, *args):
        from launcher.models import __main__ as cli
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(list(args))
        return code, buf.getvalue()

    def test_the_plan_dump_lists_every_default_model_with_both_sizes(self):
        code, text = self._run("--plan")
        self.assertEqual(code, 0)
        for tag in catalog.recommended_for(catalog.MEMORY_BUDGET_GB):
            self.assertIn(tag, text)
        # Only the levels the default plan fills are printed: low models are
        # never part of the default set (see catalog.plan_by_level).
        for key, tags in catalog.plan_by_level().items():
            if tags:
                self.assertIn("[%s]" % catalog.level_label(key), text)

    def test_the_full_dump_shows_every_group(self):
        from launcher.models import model_classes as classes
        code, text = self._run("--free", "20")
        self.assertEqual(code, 0)
        for _key, title, _desc in classes.CLASSES:
            self.assertIn(title, text)

    def test_a_bad_free_value_is_rejected_rather_than_guessed(self):
        code, _text = self._run("--free")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
