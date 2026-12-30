"""Shared plugin lifecycle and backwards-compatible renderer adapters."""
from contextlib import chdir, contextmanager, nullcontext
import os
import shutil
import sys
import subprocess

from .metrics import phase
from .publish import google_verification
from .workflow import execute_plans, read_only
from .cache import tree_signature


def ps_options(parser, cfg, *, images=False):
    parser.add_argument('--base-url', default=cfg['site']['base_url'])
    parser.add_argument('--force-extract', action='store_true')
    parser.add_argument('--force-rebuild', action='store_true')
    if images:
        parser.add_argument('--recompress-images', action='store_true')


def powershell(ctx, name):
    """Compatibility for plugins using the 0.2 PowerShell API."""
    engine = shutil.which('pwsh') or shutil.which('powershell.exe')
    if not engine:
        raise ValueError('PowerShell is required')
    args = ctx.args
    switches = {'force_extract': '-ClearExtracted', 'force_rebuild': '-ForceRebuild',
                'recompress_images': '-RecompressImages'}
    requested = [v for k, v in switches.items() if getattr(args, k, False)]
    if args.test_only:
        if requested:
            raise ValueError('--test-only 不得搭配重建或解包')
        requested = ['-TestOnly'] + (['-StaticOnly'] if args.static_only else [])
    subprocess.run([engine, '-NoProfile', '-NonInteractive', '-File', ctx.root / 'builder' / name,
                    '-SiteOutput', ctx.output, '-BaseUrl', args.base_url, *requested],
                   cwd=ctx.root, check=True)


def python_options(parser):
    parser.add_argument('--game-source')
    parser.add_argument('--frontend-only', action='store_true')
    parser.add_argument('--force-extract', action='store_true')


def python_args(ctx, *, static_checks_only=False):
    """Keep launcher options private. Static-only renderers have no mode switch."""
    args = ctx.args
    result = ['--output', str(ctx.output)]
    for key, value in vars(args).items():
        if key in ('output', 'check_core', 'report', 'explain', 'clean_cache', 'list_stale_cache') or value is None or value is False:
            continue
        if key == 'static_only' and static_checks_only:
            continue
        result.append('--' + key.replace('_', '-'))
        if value is not True:
            result.append(str(value))
    return result


def script_command(ctx, plugin):
    """Translate the common CLI to the selected script's arguments and environment."""
    settings, args = ctx.config['plugin'], ctx.args
    builder = ctx.root / 'builder'
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    script = settings['script']
    uses_env_flags = 'force_env' in settings
    cwd = builder if uses_env_flags else ctx.root
    if uses_env_flags:
        env[settings['force_env']] = '1' if args.force_rebuild or args.force_extract else '0'
        if 'images_env' in settings:
            env[settings['images_env']] = '1' if args.recompress_images else '0'
        flags = ['--output', str(ctx.output)]
        if args.test_only:
            if 'test_script' in settings:
                script = settings['test_script']
            else:
                flags.append('--test-only')
            if args.static_only:
                flags.append('--static-only')
        else:
            flags.extend(['--base-url', args.base_url])
            if args.force_extract and settings.get('clear_extracted'):
                flags.append('--clear-extracted')
    else:
        flags = python_args(ctx, static_checks_only=getattr(plugin, 'static_checks_only', False))
    return builder / script, flags, env, cwd


@contextmanager
def script_context(ctx, *, path=None, cwd=None, env=None):
    """Scope imports, working directory and renderer flags to one CLI invocation."""
    settings = dict(PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    settings.update(env or {})
    previous = {key: os.environ.get(key) for key in settings}
    search_path = sys.path.copy()
    try:
        os.environ.update(settings)
        if path is not None:
            sys.path.insert(0, str(ctx.root / 'builder' / path))
        with chdir(ctx.root / cwd) if cwd is not None else nullcontext():
            yield
    finally:
        sys.path[:] = search_path
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _legacy_hooks(ctx, plugin):
    """Adapt existing native and script plugins without requiring a lockstep migration."""
    native = getattr(plugin, 'run', None)
    if native is not None:
        return native, native, ([], dict(os.environ))

    script, flags, env, cwd = script_command(ctx, plugin)

    def execute(ctx):
        subprocess.run([sys.executable, '-B', '-X', 'utf8', script, *flags],
                       env=env, cwd=cwd, check=True)

    def verify(ctx):
        guard = nullcontext() if ctx.config['plugin'].get('test_guards_output') else read_only(
            lambda: tree_signature(ctx.output, lambda name: name.casefold() == '.git'))
        with guard:
            execute(ctx)

    return execute, verify, (flags, env)


def run_engine(ctx, plugin):
    """Keep verification isolated from preparation, building and success hooks."""
    if hasattr(plugin, 'build_plan'):
        if not callable(getattr(plugin, 'verify_site', None)):
            raise TypeError('build_plan requires verify_site(ctx)')

        def build(ctx):
            return execute_plans(plugin.build_plan(ctx))

        verify, prepare_args = plugin.verify_site, ()
    else:
        build, verify, prepare_args = _legacy_hooks(ctx, plugin)

    with plugin.site_context(ctx) if hasattr(plugin, 'site_context') else nullcontext():
        if ctx.args.test_only:
            if getattr(plugin, 'static_checks_only', False):
                print('本站僅提供靜態驗證。', flush=True)
            with phase('verify'):
                google_verification(ctx.output)
                return verify(ctx)
        if hasattr(plugin, 'prepare'):
            with phase('prepare'):
                plugin.prepare(ctx, *prepare_args)
        with phase('build'):
            result = build(ctx)
            if not any(getattr(ctx.args, mode, False) for mode in getattr(plugin, 'special_modes', ())):
                google_verification(ctx.output, create=True)
        if hasattr(plugin, 'after_build'):
            with phase('after_build'):
                plugin.after_build(ctx)
        return result
