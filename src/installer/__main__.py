#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""설치/복구 전용 진입점 — `RUN.bat --install` 또는 `python -m installer`."""
from __future__ import annotations

import argparse
import sys
from project_paths import (APP_DIR, ENV_DIR, MODEL_STORAGE_DIR, PROJECT_ROOT,
                           RUNTIME_ROOT)
from installer import utils, resources, lang_setup
from installer.steps import machine as machine_step
from installer.steps import ollama
from installer.steps import python_tools
from installer.steps import llmfit as llmfit_step
from installer.steps import speech as speech_step
from installer.steps import sandbox
from installer.steps import searxng
from installer.steps import tor
from installer.steps import warp
from installer.i18n import t

HERE = PROJECT_ROOT
ENV = ENV_DIR
ROOT = RUNTIME_ROOT


def _parse_args(argv=None):
    p = argparse.ArgumentParser(description="Local AI Agent install / repair (Windows)")
    p.add_argument("--install", action="store_true",
                   help="설치/복구 실행 (생략해도 동일)")
    p.add_argument("--skip-model",   action="store_true")
    p.add_argument("--skip-sandbox", action="store_true")
    p.add_argument("--skip-build",   action="store_true")
    p.add_argument("--skip-search",  action="store_true")
    p.add_argument("--lang",         default=None,
                   help="ko or en (default: ask user / use saved)")
    p.add_argument("--embedded", action="store_true", help=argparse.SUPPRESS)
    return p.parse_args(argv)


# ── 디스크 예산 ────────────────────────────────────────────────────
# Base installation no longer downloads models. Model choice/download belongs
# to the integrated Setup > Models page, so the installer only reserves space
# for runtimes and images here.
_RUNTIME_GB = 5.0


def _base_disk_budget() -> int:
    return int(_RUNTIME_GB) + 1


def _prepare_account_sandbox(paths, profile, args) -> str:
    """An ordinary account's own Docker sandbox image, from a private context.

    The shared ``environment\\agent\\sandbox`` folder is administrator-only,
    so the build context (a Dockerfile generated from this program, nothing
    else) is written below this account's private ``user_data``. Nothing in
    ``C:\\LocalAI`` outside ``users\\<account>`` is created or written.
    Returns ``"sandbox"`` when ready, ``""`` when skipped or failed.
    """
    from pathlib import Path
    if args.skip_sandbox:
        utils.warn(t("install.sandbox_skip", reason="--skip-sandbox"))
        return ""
    context = Path(paths["user_data"]) / "sandbox-build"
    context.mkdir(parents=True, exist_ok=True)
    private = dict(paths, sandbox=context)
    try:
        ready = sandbox.install(private, profile=profile, build_image=not args.skip_build)
    except sandbox.DockerNotAvailable as exc:
        utils.warn(t("install.sandbox_skip", reason=str(exc)))
        utils.warn(t("install.sandbox_skip_later"))
        return ""
    return "sandbox" if ready else ""


def _run_install(args) -> int:
    lang_setup.initialize_language(HERE, override=args.lang)

    utils.section(t("install.title"))
    utils.info(t("install.location", path=ROOT))
    utils.info(t("install.python_ver", ver=sys.version.split()[0]))

    utils.preflight_windows()
    utils.preflight_python()
    utils.preflight_disk(MODEL_STORAGE_DIR.parent, need_gb=_base_disk_budget())

    utils.section(t("install.resources_section"))
    spec = resources.detect(ENV)
    utils.info(f"  {spec}")
    profile = resources.compute_safety_profile(spec)
    utils.info(t("install.safety_profile", profile=profile))

    if profile.warnings:
        print()
        for w in profile.warnings:
            utils.warn(w)
        print()

    if not profile.can_run_full:
        utils.err(t("install.cant_run_full"))
        utils.warn(t("install.proceeding_in_5"))
        import time
        time.sleep(5)

    # Secure the shared executable boundary before any shared download or
    # runtime installation. UAC refusal must stop deployment, not fall through.
    ROOT.mkdir(parents=True, exist_ok=True)
    role = machine_step.ensure(ROOT, APP_DIR, HERE)
    if role == "user":
        # An ordinary account may prepare only its private state - its own
        # folder and its own Docker sandbox image. Never download, update or
        # launch a shared installer, and never write the shared model store.
        paths = utils.create_environment(ENV, manage_shared=False)
        _prepare_account_sandbox(paths, profile, args)
        from services.system.ollama_startup import reconcile
        diagnostic = reconcile(MODEL_STORAGE_DIR, lock_held=args.embedded, start=False)
        if diagnostic:
            utils.warn(diagnostic)
        utils.info("일반 사용자 설정 완료: 공용 프로그램·모델 저장소는 변경하지 않았습니다. "
                   "모델 설치·삭제와 검색/WARP 구성요소는 LocalAI 관리자 Setup에서 진행합니다.")
        return 0

    from services.system.ollama_startup import reconcile
    diagnostic = reconcile(MODEL_STORAGE_DIR, lock_held=args.embedded, start=False, strict=True)
    if diagnostic:
        utils.warn(diagnostic)
    ollama.prepare_install(ENV, MODEL_STORAGE_DIR)
    paths = utils.create_environment(ENV, manage_shared=True)
    components = []
    failed_components = []
    skipped_components = []
    utils.write_install_manifest(paths, HERE, "installing", components)

    ollama.install(paths)
    diagnostic = reconcile(MODEL_STORAGE_DIR, lock_held=args.embedded, start=False)
    if diagnostic:
        utils.warn(diagnostic)
    ollama.start_service(paths)
    components.append("ollama")

    # Model selection/download is intentionally not part of the console
    # installer anymore. The desktop Models page is the single source of truth:
    # selection, disk plan, install/remove and progress all stay in one window.
    skipped_components.append("models")
    if args.skip_model:
        utils.info("모델 다운로드 생략 (--skip-model)")
    else:
        utils.info("모델은 설치 완료 후 RUN.bat --manage > Models에서 선택하고 받습니다.")

    # Optional, read-only fit analyzer. Never make core installation depend on it.
    # (Only administrators reach this point; ordinary accounts returned above.)
    if llmfit_step.install(paths, log=utils.info):
        components.append("llmfit")
    else:
        skipped_components.append("llmfit")
        utils.warn("LLMfit 준비 실패: 모델 카탈로그 추정값을 사용합니다.")

    # Optional speech runtime for Tools > subtitles. Same rule as LLMfit: a
    # failure is reported and skipped, never a reason to stop the install.
    if speech_step.install(paths, log=utils.info):
        components.append("speech")
    else:
        skipped_components.append("speech")
        utils.warn("자막 엔진 준비 실패: Tools → 자막 만들기에서 다시 설치할 수 있습니다.")

    if python_tools.install_anythingllm(paths, profile):
        components.append("anythingllm")
    else:
        failed_components.append("anythingllm")
        utils.warn("AnythingLLM 설치가 완료되지 않았습니다. RUN.bat --install에서 다시 시도할 수 있습니다.")

    if python_tools.install_open_interpreter(paths, profile):
        components.append("open_interpreter")
    else:
        failed_components.append("open_interpreter")
        utils.warn("Open Interpreter 설치가 완료되지 않았습니다. RUN.bat --install에서 다시 시도할 수 있습니다.")

    if not args.skip_sandbox:
        try:
            if sandbox.install(paths, profile=profile, build_image=not args.skip_build):
                components.append("sandbox")
            elif args.skip_build:
                skipped_components.append("sandbox")
            else:
                failed_components.append("sandbox")
                utils.warn("샌드박스 이미지를 만들지 못했습니다. RUN.bat --install에서 다시 시도할 수 있습니다.")
        except sandbox.DockerNotAvailable as e:
            skipped_components.append("sandbox")
            utils.warn(t("install.sandbox_skip", reason=str(e)))
            utils.warn(t("install.sandbox_skip_later"))
    else:
        skipped_components.append("sandbox")
        utils.warn(t("install.sandbox_skip", reason="--skip-sandbox"))

    if not args.skip_search:
        try:
            sandbox._check_docker()
            if searxng.install(paths):
                components.append("searxng")
            else:
                failed_components.append("searxng")
                utils.warn("SearXNG 이미지를 준비하지 못했습니다. RUN.bat --install 로 다시 시도할 수 있습니다.")
        except sandbox.DockerNotAvailable as e:
            skipped_components.append("searxng")
            utils.warn(t("install.searxng_skip", reason=str(e)))
    else:
        skipped_components.append("searxng")
        utils.warn(t("install.searxng_skip_optional"))

    # Search is one UI choice. When it is unchecked, both SearXNG and its
    # Tor relay stay untouched instead of silently installing half the feature.
    if not args.skip_search:
        try:
            if tor.install(paths):
                components.append("tor")
            else:
                failed_components.append("tor")
                utils.warn("Tor 이미지를 준비하지 못해 SearXNG 검색 경로가 완전하지 않습니다.")
        except Exception as exc:
            failed_components.append("tor")
            utils.warn("Tor 이미지 준비 중 오류: " + repr(exc))
    else:
        skipped_components.append("tor")
        utils.info("Tor 준비 생략 — Search가 선택되지 않았습니다.")

    # WARP is the default network mode and its HTTP bridge reuses either the
    # sandbox image or the SearXNG image. Run this after both image-producing
    # steps so 'warp' means the complete path can actually start.
    try:
        if warp.install(paths):
            components.append("warp")
        else:
            failed_components.append("warp")
            utils.warn("기본 WARP 네트워크 경로를 준비하지 못했습니다. Direct/Block은 사용할 수 있지만 WARP는 복구가 필요합니다.")
    except Exception as exc:
        failed_components.append("warp")
        utils.warn("WARP 설치 중 오류: " + repr(exc))

    # Re-audit after the third-party installers: they may add explicit file
    # grants despite the shared root having a read/execute-only policy.
    if role == "admin":
        from integrations.windows import machine as windows_machine
        from integrations.windows import program_security
        policy = windows_machine.load_trusted_policy(ROOT)
        if policy is None:
            raise RuntimeError("LocalAI 관리자 정책을 읽지 못해 설치를 완료할 수 없습니다.")
        program_security.ensure(ROOT, policy, log=utils.info, force=True)

    status = "partial" if failed_components else "installed"
    utils.write_install_manifest(
        paths, HERE, status, components,
        failed_components=failed_components,
        skipped_components=skipped_components,
    )
    if failed_components:
        utils.warn("일부 필수 구성요소가 준비되지 않았습니다: " + ", ".join(failed_components))
        utils.warn("Setup UI에서 상태를 확인하고 필요한 항목을 다시 실행하세요.")
    utils.finalize_summary(paths, HERE)

    if not args.embedded:
        try:
            input("\n" + t("common.exit_prompt"))
        except (EOFError, KeyboardInterrupt, RuntimeError, OSError):
            pass
    return 0


def main(argv=None) -> int:
    # Management belongs to the shared Setup desktop app. This module has one
    # responsibility: install or repair the managed environment.
    return _run_install(_parse_args(argv))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(f"\n{t('install.user_interrupt')}")
        sys.exit(130)
