"""render.yaml: Render starts the app the way this repository expects, with every setting the app reads."""
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
BLUEPRINT = (ROOT / "render.yaml").read_text(encoding="utf-8")


def setting_names():
    return set(re.findall(r"- key: (\w+)", BLUEPRINT))


def test_render_runs_pen_pal_with_one_threaded_worker():
    assert "name: pen-pal" in BLUEPRINT and "healthCheckPath: /healthz" in BLUEPRINT
    assert "flask --app penpal upgrade-db &&" in BLUEPRINT
    assert '"penpal:create_app()"' in BLUEPRINT and "--workers 1" in BLUEPRINT and "gthread" in BLUEPRINT


def test_every_setting_the_app_reads_is_in_the_blueprint():
    code = (ROOT / "penpal" / "__init__.py").read_text(encoding="utf-8")
    read = set(re.findall(r'os\.environ\.get\("(\w+)"', code)) | set(re.findall(r'env_int\("(\w+)"', code))
    read -= {"RENDER", "BASE_URL"}   # Render sets RENDER itself; BASE_URL is only for a local default
    assert read <= setting_names(), read - setting_names()


def test_secrets_are_made_by_render_or_pasted_never_written_here():
    for key in ("SECRET_KEY", "ENCRYPTION_KEY"):
        assert re.search(rf"- key: {key}\n\s+generateValue: true", BLUEPRINT)
    for key in ("DATABASE_URL", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
        assert re.search(rf"- key: {key}\n\s+sync: false", BLUEPRINT)


def test_the_example_env_and_the_deploy_guide_name_the_limits():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    for key in ("DAILY_CAP_CENTS", "USER_DRAFTS_PER_DAY", "DEMO_DRAFTS_PER_DAY"):
        assert key in example and key in guide and key in setting_names()
