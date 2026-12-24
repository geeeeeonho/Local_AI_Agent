"""Single model-management boundary for the new application layer."""
from __future__ import annotations
from pathlib import Path
from core.events import EventBus
from core.persistence import file_lock
from integrations.ollama.client import is_cloud_tag, local_model_name, model_name
from project_paths import model_mutation_lock_path
from launcher.models import model_files as index


class ModelService:
    def __init__(self, inference, *, events=None, lock_path=None):
        self.inference = inference
        self.model_dir, self.client = inference.model_dir, inference.client
        self.events = events if events is not None else EventBus()
        # The bytes being changed are machine-wide, so the lock must be too.
        # Keep an explicit override for focused tests/embedders, but the default
        # always lives inside the same shared model store it protects.
        self.lock_path = (
            Path(lock_path)
            if lock_path is not None
            else model_mutation_lock_path(self.model_dir)
        )

    def list_models(self):
        self.inference.ensure_ready()
        return self.client.list_models()

    def management_access(self, *, refresh=False):
        """Whether this account may install/remove models here, and why not."""
        from integrations import model_access
        return model_access.management_access(self.model_dir, refresh=refresh)

    def refresh_index(self):
        # MODEL_INDEX.json/MODEL_FILES.csv live in the shared store, which only
        # administrators may write. Everyone else reads the store directly.
        if not self.management_access()['allowed']:
            return None
        return index.refresh(self.model_dir, log=lambda message:
                             self.events.emit('runtime.progress', {'service': 'models', 'message': message}))

    def require_management(self, name=None):
        from integrations import model_access
        try:
            model_access.require_management(self.model_dir)
        except PermissionError as exc:
            message = str(exc) or model_access.DENIED
            self.events.emit('runtime.error', {
                'service': 'models', 'model': name, 'detail': message,
            })
            raise RuntimeError(message) from exc

    def _change(self, name, operation, cancel=None):
        name = model_name(name) if operation == 'remove' else local_model_name(name)
        # Checked before the lock, the broker or any download: an ordinary
        # account must not even start a change the ACL would refuse midway.
        self.require_management(name)
        try:
            with file_lock(self.lock_path, timeout=0):
                self.inference.ensure_ready()
                # Actual ManagedInference validates the destination broker.
                # Never trust a matching model list for destructive changes:
                # a separately running Ollama may use another model store.
                runtime = getattr(self.inference, 'runtime', None)
                check = getattr(runtime, 'validate_mutation_store', None)
                if callable(check):
                    check()
                try:
                    if operation == 'install':
                        extra = {'cancel': cancel} if cancel is not None else {}
                        self.client.pull(name, progress=lambda value:
                            self.events.emit('runtime.progress', {**value, 'service': 'models', 'model': name}),
                            **extra)
                    else:
                        self.client.remove(name)
                except Exception as exc:
                    self.events.emit('runtime.error', {'service': 'models', 'model': name, 'detail': str(exc)})
                    raise
                finally:
                    # A failed/interrupted pull may still have changed on-disk state.
                    out = self.refresh_index()
                result = {'model': name, 'operation': operation, 'index_refreshed': out is not None}
                self.events.emit('model.changed', result)
                return result
        except TimeoutError as exc:
            message = "다른 LocalAI 창에서 모델 관리 작업이 진행 중입니다."
            self.events.emit('runtime.error', {
                'service': 'models', 'model': name, 'detail': message,
            })
            raise RuntimeError(message) from exc
        except PermissionError as exc:
            message = (
                "공용 모델 관리 경로를 쓸 권한이 없습니다: %s. "
                "모델 변경은 LocalAI 관리자 계정에서만 할 수 있습니다. 관리자인데도 "
                "이 메시지가 보이면 [설치 / 복구]로 모델 저장소 권한을 다시 보호하세요."
                % self.lock_path.parent
            )
            self.events.emit('runtime.error', {
                'service': 'models', 'model': name, 'detail': message,
            })
            raise RuntimeError(message) from exc

    def install_model(self, name, *, cancel=None):
        """Explicit management download, not an agent/session network operation."""
        return self._change(name, 'install', cancel)

    def remove_model(self, name):
        return self._change(name, 'remove')

    def inventory(self):
        """Read a full on-disk snapshot without starting inference."""
        return index.build_index(self.model_dir)

    def disk_usage(self):
        return index.build_index(self.model_dir)['totals']

    # ── selection and stack views ──────────────────────────────────────────
    # These read the on-disk index rather than Ollama's HTTP API, so the model
    # screen still tells the truth while the server is stopped.

    def installed_tags(self):
        """Model names actually present in the store. Does not start Ollama.

        The store alone, deliberately: this feeds a management screen that has
        to stay truthful while the router is stopped, and that offers to delete
        files - which is a question about the directory, not about what some
        server is willing to serve.
        """
        return set(self.inventory_view(router=False).tags)

    def inventory_view(self, *, router=True):
        """What this machine can use, through the one model-check pipeline."""
        from integrations.ollama import inventory
        return inventory.read(self.model_dir, router=router)

    def installed_summary(self):
        """All installed local tags, including names outside the curated catalogue.

        A tag present only on a different running Ollama server is displayed
        read-only: absence from our model store is never deletion permission.
        """
        from launcher.models import model_catalog as catalog
        from integrations.ollama.client import is_cloud_tag

        snapshot = self.inventory_view()
        disk = {tag.casefold(): tag for tag in (snapshot.on_disk or ())
                if not is_cloud_tag(tag)}
        server = {tag.casefold(): tag for tag in (snapshot.served or ())
                  if not is_cloud_tag(tag)}
        curated = {tag.casefold() for tag in catalog.catalog_tags()}
        models = []
        for key in sorted(set(disk) | set(server)):
            on_disk = None if snapshot.on_disk is None else key in disk
            served = None if snapshot.served is None else key in server
            if on_disk and served:
                status = '공용 저장소 · 실행 가능'
            elif on_disk and served is False:
                status = '공용 저장소 · 서버에서 보이지 않음'
            elif on_disk:
                status = '공용 저장소 · 서버 미확인'
            elif served and on_disk is False:
                status = '현재 서버에서만 발견 · 읽기 전용'
            else:
                status = '현재 서버에서 확인 · 저장소 미확인'
            models.append({
                'tag': disk.get(key) or server[key],
                'catalogued': key in curated,
                'on_disk': on_disk, 'served': served, 'status': status,
            })
        return {
            'models': models, 'source': snapshot.source,
            'store_path': snapshot.store_path,
            'router_reachable': snapshot.router_reachable,
            'on_disk_complete': snapshot.on_disk_complete,
        }

    def external_store_settings(self):
        """Windows variables seen by standalone Ollama CLI/tray launches."""
        from integrations.ollama import sharing
        return sharing.external_store_settings(self.model_dir)

    def connect_external_store(self):
        """Explicit opt-in; never silently overwrite an Ollama path."""
        from integrations.ollama import sharing
        return sharing.connect_external_store(self.model_dir)

    def catalog_memory_gb(self, tag):
        """카탈로그에 있는 모델의 메모리 추정(GB), 없으면 None. 화면이 launcher를 직접 읽지 않게 여기서 준다."""
        from launcher.models import model_catalog as catalog
        entry = catalog.by_tag().get(tag) if tag else None
        return entry.memory_gb if entry else None

    def catalog(self, *, installed=None, budget_gb=None):
        """Catalog rows for the selection view, each with its install state."""
        from launcher.models import model_catalog as catalog
        budget = catalog.MEMORY_BUDGET_GB if budget_gb is None else float(budget_gb)
        present = catalog.canonicalize_installed(
            self.installed_tags() if installed is None else installed)
        # Installation planning uses physical GPU capacity (not momentary free
        # VRAM, which can already contain a model). Keep the original budget
        # behaviour for machines without supported discrete VRAM probing.
        gpu = None
        analysis = None
        if budget_gb is None:
            from core.gpu_memory import detect_gpu_memory
            gpu = detect_gpu_memory()
            if gpu is not None:
                budget = min(budget, max(0.0, gpu.total_gib - gpu.reserve_gib))
                from integrations.llmfit.client import analyze
                analysis = analyze(context=4096,
                                   gpu_capacity_gib=budget, timeout=12)
        recommended = catalog.recommended_for(budget)
        if analysis and analysis.get('available'):
            from services.models.advisor import fit_for
            table = catalog.by_tag()
            for tag in tuple(recommended):
                estimate = fit_for(tag, table[tag].memory_gb, analysis)
                if (estimate['source'] == 'llmfit'
                        and (estimate['mode'] in ('offload', 'cpu')
                             or estimate['fit'] == 'too_tight')):
                    recommended.discard(tag)
        models = []
        for entry in catalog.all_entries():
            level = catalog.level_of(entry.tag)
            models.append({
                'tag': entry.tag, 'role': entry.role, 'desc': entry.desc,
                'cloud': is_cloud_tag(entry.tag),
                'note': entry.note, 'group': entry.group, 'kind': entry.kind,
                # Task-specific UI spotlight, independent of core auto-install.
                'spotlight_for': entry.spotlight_for,
                'size_gb': float(entry.size_gb), 'memory_gb': float(entry.memory_gb),
                'level': level or '', 'level_label': catalog.level_label(level) if level else '',
                'installed': entry.tag in present,
                'recommended': entry.tag in recommended,
            })
        role_tiers = self._role_tiers()
        return {
            'budget_gb': budget, 'models': models, 'role_tiers': role_tiers,
            'recommended': sorted(recommended),
            # Models the user pulled themselves. Listed so unchecking one is a
            # deliberate removal rather than an invisible leftover.
            'extra_installed': sorted(present - catalog.catalog_tags()),
            # Remote tags occupy no disk, so the store never sees them; report
            # them separately rather than letting them look like local models.
            'cloud_installed': sorted(tag for tag in present if is_cloud_tag(tag)),
            'plan': {key: [tag for tag in tags if tag in recommended]
                     for key, tags in catalog.plan_by_level(budget).items()},
            'levels': self._levels(),
        }

    @staticmethod
    def _levels():
        """[(key, label, memory range text)], heaviest level first."""
        from launcher.models import model_catalog as catalog
        return [(key, catalog.level_label(key), catalog.level_range(key))
                for key in catalog.LEVEL_KEYS]

    @staticmethod
    def _role_tiers():
        """Every role's tiers, read from TIERS and not inferred from catalog.group.

        Shared models can serve several roles without becoming duplicate
        installation choices on the desktop.
        """
        from launcher.models import model_catalog as catalog
        from launcher.models import model_roles as roles, model_classes as classes
        role_tiers = []
        for key, title, description in classes.CLASSES:
            tier_rows = []
            for number, tier in enumerate(roles.TIERS.get(key, ()), start=1):
                level = catalog.level_of(tier['primary'])
                tier_rows.append({
                    'number': number, 'level': level or '',
                    'level_label': catalog.level_label(level) if level else str(number),
                    'primary': tier['primary'], 'alts': list(tier.get('alts', ())),
                })
            role_tiers.append({
                'key': key, 'title': title, 'desc': description, 'tiers': tier_rows,
            })
        return role_tiers

    def choice_guide(self):
        """What a tool's model picker shows beside each installed name.

        The same classification as the Models screen (level, roles, note) plus
        the GPU snapshot. LLMfit's answer is cached and shared with that screen.
        """
        from launcher.models import model_catalog as catalog
        roles_of = {}
        for role in self._role_tiers():
            title = role['title'].split(' (', 1)[0]
            for tier in role['tiers']:
                for tag in (tier['primary'], *tier['alts']):
                    titles = roles_of.setdefault(tag, [])
                    if title not in titles:
                        titles.append(title)
        models = {}
        for entry in catalog.all_entries():
            level = catalog.level_of(entry.tag) if entry.kind == 'chat' else None
            models[entry.tag.casefold()] = {
                'tag': entry.tag, 'kind': entry.kind, 'level': level or '',
                'level_label': catalog.level_label(level) if level else '',
                'roles': roles_of.get(entry.tag, []) or (
                    ['RAG 임베딩'] if entry.kind == 'embed' else []),
                'note': entry.note, 'memory_gb': float(entry.memory_gb),
            }
        return {'models': models, 'levels': self._levels(),
                'snapshot': self.gpu_advisor_snapshot()}

    def gpu_advisor_snapshot(self):
        """Explicit Models-page GPU usage + read-only fit recommendations.

        No Ollama start, download, device allocation or continuous sampling.
        A loaded model has already consumed free VRAM; the UI avoids adding
        its memory a second time.
        """
        from core.gpu_memory import detect_gpu_memory
        from integrations.llmfit.client import analyze
        from launcher.models import model_catalog as catalog
        from services.models.advisor import fit_for, DEFAULT_CONTEXT
        local = self.local_gpu_estimates()
        gpu = detect_gpu_memory()
        if gpu is None:
            # Without a GPU reading the bars stay empty, but what a model on
            # disk would need is still known from its own file.
            return {'gpu': None, 'estimates': self._estimates(
                        catalog, local, lambda entry: fit_for(entry.tag, entry.memory_gb)),
                    'local': local, 'loaded_tags': [],
                    'loaded_known': False, 'llmfit_available': False,
                    'reason': 'NVIDIA GPU 메모리 정보를 확인할 수 없습니다.'}
        capacity = max(0.0, gpu.total_gib - gpu.reserve_gib)
        result = analyze(context=DEFAULT_CONTEXT, gpu_capacity_gib=capacity, timeout=12)
        estimates = self._estimates(
            catalog, local, lambda entry: fit_for(entry.tag, entry.memory_gb, result))
        loaded_tags = []
        loaded_known = False
        try:
            # This is a *read* on the existing loopback Ollama router.
            # Never boot Ollama to update the progress bars.
            loaded = self.client.loaded_models()
            loaded_tags = [str(item.get('name') or item.get('model') or '')
                           for item in loaded]
            loaded_known = True
        except (AttributeError, OSError, RuntimeError, ValueError, TimeoutError):
            pass
        return {
            'gpu': {'total_gib': gpu.total_gib, 'free_gib': gpu.free_gib,
                    'reserve_gib': gpu.reserve_gib, 'budget_gib': gpu.budget_gib},
            'estimates': estimates, 'local': local, 'loaded_tags': loaded_tags,
            'loaded_known': loaded_known, 'llmfit_available': result['available'],
            'reason': result.get('reason', ''),
        }

    @staticmethod
    def _estimates(catalog, local, catalogue_fit):
        """Catalogue rows (GGUF file > LLMfit > catalogue) plus installed
        models outside the catalogue, which only their own file can describe."""
        from services.models.advisor import with_local
        estimates = {}
        for entry in catalog.all_entries():
            name = catalog.find_installed(entry.tag, local)
            estimates[entry.tag] = with_local(catalogue_fit(entry),
                                              local.get(name) if name else None)
        for name, parts in local.items():
            if catalog.find_installed(name, estimates) is None:
                estimates[name] = with_local({}, parts)
        return estimates

    #: A params layer is a few hundred bytes of JSON; refuse anything larger.
    _MAX_PARAMS_BYTES = 64 * 1024

    def local_gpu_estimates(self):
        """{installed name: GGUF parts} for every model whose weights are on disk.

        Reads only manifests and the GGUF header of each weights blob (see
        ``core.models.gguf``). A model whose file is missing, partial or not
        GGUF is simply absent and keeps its catalogue/LLMfit estimate.
        """
        import json
        from core.models import gguf
        from launcher.models.model_index import model_layers
        from services.models.advisor import DEFAULT_CONTEXT
        root = Path(self.model_dir)
        blobs = root / 'blobs'
        result = {}
        try:
            layers_by_model = model_layers(root)
        except OSError:
            return result
        for name, layers in layers_by_model.items():
            weights = [item for item in layers if item['layer'] == 'weights']
            if len(weights) != 1:
                continue
            extra = sum(item['size_bytes'] for item in layers
                        if item['layer'] == 'projector')
            context = DEFAULT_CONTEXT
            for item in layers:
                if item['layer'] != 'params' or item['size_bytes'] > self._MAX_PARAMS_BYTES:
                    continue
                try:
                    params = json.loads((blobs / item['file_name']).read_text('utf-8'))
                    if isinstance(params.get('num_ctx'), int) and params['num_ctx'] > 0:
                        context = params['num_ctx']
                except (OSError, ValueError, AttributeError):
                    pass
            path = blobs / weights[0]['file_name']
            try:
                if path.stat().st_size != weights[0]['size_bytes']:
                    continue                       # still downloading or damaged
                parts = gguf.estimate(weights[0]['size_bytes'], gguf.cached_metadata(path),
                                      context=context, extra_bytes=extra)
            except (OSError, gguf.GgufError):
                continue
            parts['model_context'] = context
            result[name] = parts
        return result

    def current_stack(self, *, free_gb=None, installed=None):
        """What each role would actually load right now, and whether it is here.

        The choice comes from the canonical ladder resolver, not a second copy of
        that policy; this only reports it alongside on-disk presence.
        """
        from launcher.models import model_catalog as catalog
        from launcher.models import model_roles as roles
        present = catalog.canonicalize_installed(
            self.installed_tags() if installed is None else installed)
        free = roles.detect_free_memory_gb() if free_gb is None else float(free_gb)
        # GPU probing is an explicit Models-page operation, not an idle poll.
        # It reports estimates only; existing user-selected models are kept.
        from core.gpu_memory import detect_gpu_memory
        gpu = detect_gpu_memory()
        gpu_choice_budget = None
        if gpu is not None:
            try:
                # Existing loaded models already occupy reported free VRAM.
                # Reuse the old RAM-first policy while a model is loaded or
                # when the Ollama state cannot be read reliably.
                if not self.client.loaded_models():
                    gpu_choice_budget = gpu.budget_gib
            except (AttributeError, OSError, RuntimeError, ValueError, TimeoutError):
                pass
        rows = []
        for role in roles.ROLES:
            try:
                # The store we already read is the answer; asking Ollama again
                # would be five HTTP calls for one screen, and would report a
                # different choice whenever the server happens to be stopped.
                chosen = roles.resolve_ladder(
                    role.name, free, installed=present,
                    gpu_budget_gb=gpu_choice_budget)
            except Exception:
                chosen = None
            ladder = []
            for number, tier in enumerate(roles.TIERS.get(role.name, ()), start=1):
                level = catalog.level_of(tier['primary'])
                for position, tag in enumerate([tier['primary'], *tier.get('alts', ())]):
                    memory = catalog.memory_gb(tag)
                    ladder.append({
                        'tag': tag,
                        'need_gb': float(memory if memory is not None else tier['need']),
                        'on_disk': catalog.is_installed(tag, present),
                        'tier': number,
                        'level_label': catalog.level_label(level) if level else str(number),
                        'is_primary': position == 0,
                    })
            # The requirement that matters is the rung that will actually load,
            # not the role's top tier; showing the latter put "18.0 GB" beside a
            # 7.6 GB model.
            need = next((rung['need_gb'] for rung in ladder if rung['tag'] == chosen),
                        float(role.need_gb))
            rows.append({
                'name': role.name, 'label': role.label,
                'chosen': chosen or '', 'need_gb': need,
                'top_need_gb': float(role.need_gb),
                'on_disk': bool(chosen) and catalog.is_installed(chosen, present),
                'gpu_fit': (need <= gpu.budget_gib) if chosen and gpu else None,
                'ladder': ladder,
            })
        return {
            'free_gb': free, 'budget_gb': catalog.MEMORY_BUDGET_GB, 'roles': rows,
            'gpu': ({'total_gib': gpu.total_gib, 'free_gib': gpu.free_gib,
                     'reserve_gib': gpu.reserve_gib, 'budget_gib': gpu.budget_gib}
                    if gpu else None),
        }

    def storage(self):
        """Where models land, and whether there is room for more there.

        Reported against the nearest existing ancestor when the store itself has
        not been created yet, because a fresh machine has no C:\\LocalAI\\models but
        does have the drive it will live on.
        """
        import shutil
        path = Path(self.model_dir)
        probe, exists = path, path.is_dir()
        if not exists:
            for parent in path.parents:
                if parent.is_dir():
                    probe = parent
                    break
            else:
                probe = None
        usage = None
        if probe is not None:
            try:
                usage = shutil.disk_usage(probe)
            except OSError:
                usage = None
        from core import ollama_paths
        return {
            'path': str(path), 'exists': exists,
            'measured_at': None if probe is None else str(probe),
            'total_bytes': None if usage is None else usage.total,
            'free_bytes': None if usage is None else usage.free,
            # Ollama's own default sits in one account's profile. Saying which
            # kind of store this is tells the user whether the machine's other
            # Windows accounts will see the same models.
            'shared': ollama_paths.models_dir_is_shared(path=path),
            'per_user': ollama_paths.is_per_user_store(path),
        }

    def sharing(self):
        """Whether the machine's other accounts can really use this store.

        The path having the right shape is not the same as the machine being
        set up for it: publishing the machine-scope OLLAMA_MODELS needs
        administrator rights and can simply have failed during setup. Saying
        "모든 계정 공용" on the strength of the path alone told those users
        something false.
        """
        from integrations.ollama import sharing
        state = sharing.read(self.model_dir)
        access = self.management_access()
        return {'path': state.path, 'every_account': state.every_account,
                'readable_by_users': state.readable_by_users,
                'manageable_by_users': state.manageable_by_users,
                'blockers': list(state.blockers),
                'repairable': state.repairable and access['allowed'],
                'can_manage': access['allowed'], 'manage_reason': access['reason'],
                'reasons': list(sharing.describe(state))}

    def repair_sharing(self):
        """Readable by every account, writable only by administrators. Idempotent."""
        from integrations.ollama import sharing
        self.require_management(None)
        result = sharing.repair(self.model_dir)
        after = result['after']
        payload = {'path': result['path'], 'every_account': result['every_account'],
                   'can_manage': True, 'manage_reason': '',
                   'readable_by_users': after.readable_by_users,
                   'manageable_by_users': after.manageable_by_users,
                   'blockers': list(result['blockers']),
                   'repaired': list(result['repaired']), 'failed': list(result['failed']),
                   'reasons': list(sharing.describe(after))}
        self.events.emit('models.sharing', payload)
        return payload

    def overview(self, *, free_gb=None):
        """Catalogue and stack from one scan of the store.

        Both views need the installed set, and reading it twice means walking
        the whole store twice to answer one question.
        """
        installed = self.installed_tags()
        return (self.catalog(installed=installed),
                self.current_stack(free_gb=free_gb, installed=installed))

    def plan_changes(self, desired, *, installed=None):
        """Checked means 'should exist': the difference is the work to do."""
        from launcher.models import model_catalog as catalog
        wanted = catalog.canonicalize_installed(desired)
        present = catalog.canonicalize_installed(
            self.installed_tags() if installed is None else installed)
        install = sorted(wanted - present)
        download_gb = catalog.download_gb(install)
        store = self.storage()
        free_gb = None if store['free_bytes'] is None else store['free_bytes'] / 1024 ** 3
        return {
            'install': install, 'remove': sorted(present - wanted),
            # Ollama shares blob layers between models, so a sum of catalogue
            # sizes is the ceiling, not the exact cost.
            'download_gb': download_gb, 'download_is_upper_bound': True,
            'free_gb': free_gb, 'storage': store,
            'fits': None if free_gb is None else download_gb <= free_gb,
        }
