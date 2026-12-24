from pathlib import Path

import yaml

NODE_WORKFLOW = Path(".github/workflows/package-node.yml")
CONTROL_PLANE_WORKFLOW = Path(".github/workflows/package-control-plane.yml")
CLIENT_WORKFLOW = Path(".github/workflows/tauri-packages.yml")
CI_WORKFLOW = Path(".github/workflows/ci.yml")


def _workflow(path: Path) -> dict[object, object]:
    return yaml.safe_load(path.read_text())


def _step_index(steps: list[dict[str, object]], marker: str) -> int:
    return next(index for index, step in enumerate(steps) if marker in str(step.get("run", "")))


def _step_index_by_action(steps: list[dict[str, object]], action: str) -> int:
    return next(
        index for index, step in enumerate(steps) if str(step.get("uses", "")).startswith(action)
    )


def test_node_workflow_is_manual_and_reusable() -> None:
    workflow = _workflow(NODE_WORKFLOW)
    triggers = workflow[True]

    assert workflow["name"] == "Package A · Linux Node"
    assert set(triggers) == {"workflow_dispatch", "workflow_call"}
    dispatch_version = triggers["workflow_dispatch"]["inputs"]["version"]
    assert dispatch_version["description"].startswith("Build version override")
    assert dispatch_version["required"] is False
    assert dispatch_version["default"] == ""
    assert dispatch_version["type"] == "string"
    assert triggers["workflow_call"]["inputs"]["release_tag"] == {
        "description": "Validated v-prefixed release tag; empty for manual packaging",
        "required": False,
        "default": "",
        "type": "string",
    }
    assert triggers["workflow_call"]["inputs"]["version"] == {
        "description": "Non-release build version override",
        "required": False,
        "default": "",
        "type": "string",
    }
    assert workflow["permissions"] == {"contents": "read"}


def test_node_workflow_owns_names_retention_and_build_commands() -> None:
    text = NODE_WORKFLOW.read_text()

    for required in (
        "termflow-node-linux-x86_64",
        "termflow-${release_tag}-node-linux-x86_64",
        "retention_days=14",
        "retention_days=1",
        "scripts/release/build_node_bundle.sh",
        "scripts/release/prepare_version.py",
        "scripts/release/render_node_installer.py",
        "scripts/release/verify_node_bundle.sh",
        '--repository "$GITHUB_REPOSITORY"',
        "actions/upload-artifact@",
        "release-assets/SHA256SUMS",
    ):
        assert required in text
    assert "TERMFLOW_BUILD_VERSION" in text
    assert text.index("scripts/release/prepare_version.py") < text.index(
        "uv sync --frozen --all-packages"
    )


def test_node_workflow_has_docker_packaging_and_tag_publication() -> None:
    workflow = _workflow(NODE_WORKFLOW)

    assert set(workflow["jobs"]) == {"prepare", "package", "package-docker", "publish"}
    assert workflow["jobs"]["package-docker"]["needs"] == "prepare"
    assert workflow["jobs"]["publish"]["needs"] == ["prepare", "package", "package-docker"]
    assert workflow["jobs"]["publish"]["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
    }


def test_node_docker_artifact_and_tag_publication_are_separated() -> None:
    text = NODE_WORKFLOW.read_text()

    for required in (
        "termflow-node-docker",
        "termflow-${release_tag}-node-docker",
        "termflow-node.tar",
        "scripts/build-node-image.sh",
        "scripts/verify-node-image.sh",
        "scripts/release/archive_node_image.sh",
        "linux/amd64,linux/arm64",
        "ghcr.io/${owner}/termflow-node",
        'image_tag="${RELEASE_TAG//+/_}"',
        "docker/login-action@",
        "docker buildx build",
        "cosign sign",
    ):
        assert required in text
    assert "if: ${{ needs.prepare.outputs.is_release == 'true' }}" in text
    assert "is_prerelease: ${{ steps.context.outputs.is_prerelease }}" in text
    assert "IS_PRERELEASE: ${{ needs.prepare.outputs.is_prerelease }}" in text
    assert "RELEASE_TAG: ${{ needs.prepare.outputs.tag }}" in text
    assert '[[ "$IS_PRERELEASE" == "false" ]]' in text
    assert "TERMFLOW_BUILD_VERSION" in text


def test_node_materializes_version_before_docker_builds() -> None:
    workflow = _workflow(NODE_WORKFLOW)

    for job_name, build_marker in (
        ("package-docker", "scripts/build-node-image.sh"),
        ("publish", "docker buildx build"),
    ):
        steps = workflow["jobs"][job_name]["steps"]
        materialize = next(
            index
            for index, step in enumerate(steps)
            if "scripts/release/prepare_version.py" in str(step.get("run", ""))
        )
        build = next(
            index for index, step in enumerate(steps) if build_marker in str(step.get("run", ""))
        )
        assert materialize < build


def test_control_plane_workflow_is_manual_and_reusable() -> None:
    workflow = _workflow(CONTROL_PLANE_WORKFLOW)
    triggers = workflow[True]

    assert workflow["name"] == "Package B + Web C · Control Plane"
    assert set(triggers) == {"workflow_dispatch", "workflow_call"}
    assert triggers["workflow_dispatch"]["inputs"]["version"]["default"] == ""
    assert "release_tag" in triggers["workflow_call"]["inputs"]
    assert triggers["workflow_call"]["inputs"]["version"]["default"] == ""
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["publish"]["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
    }
    assert workflow["jobs"]["publish"]["needs"] == ["prepare", "package"]


def test_control_plane_manual_artifact_and_tag_publication_are_separated() -> None:
    text = CONTROL_PLANE_WORKFLOW.read_text()

    for required in (
        "termflow-control-plane",
        "termflow-${release_tag}-control-plane",
        "termflow-control-plane.tar",
        "scripts/build-control-plane-image.sh",
        "scripts/verify-control-plane-image.sh",
        "scripts/release/verify_control_plane_release_image.sh",
        "scripts/release/archive_control_plane_image.sh",
        "scripts/release/prepare_version.py",
        "linux/amd64,linux/arm64",
        "ghcr.io/${owner}/termflow-control-plane",
        'image_tag="${RELEASE_TAG//+/_}"',
        "docker/login-action@",
        "docker buildx build",
    ):
        assert required in text
    assert "if: ${{ needs.prepare.outputs.is_release == 'true' }}" in text
    assert "is_prerelease: ${{ steps.context.outputs.is_prerelease }}" in text
    assert "IS_PRERELEASE: ${{ needs.prepare.outputs.is_prerelease }}" in text
    assert "RELEASE_TAG: ${{ needs.prepare.outputs.release_tag }}" in text
    assert '[[ "$IS_PRERELEASE" == "false" ]]' in text
    assert '[[ "$RELEASE_TAG" != *-* ]]' not in text
    assert "TERMFLOW_BUILD_VERSION" in text


def test_control_plane_materializes_each_image_build_checkout() -> None:
    workflow = _workflow(CONTROL_PLANE_WORKFLOW)

    for job_name, build_marker in (
        ("package", "scripts/build-control-plane-image.sh"),
        ("publish", "docker buildx build"),
    ):
        steps = workflow["jobs"][job_name]["steps"]
        materialize = next(
            index
            for index, step in enumerate(steps)
            if "scripts/release/prepare_version.py" in str(step.get("run", ""))
        )
        build = next(
            index for index, step in enumerate(steps) if build_marker in str(step.get("run", ""))
        )
        assert materialize < build


def test_client_workflow_is_manual_and_reusable() -> None:
    workflow = _workflow(CLIENT_WORKFLOW)
    triggers = workflow[True]

    assert workflow["name"] == "Package C · Native Clients"
    assert set(triggers) == {"workflow_dispatch", "workflow_call"}
    assert triggers["workflow_dispatch"]["inputs"]["platform"]["default"] == "all"
    assert triggers["workflow_dispatch"]["inputs"]["version"]["default"] == ""
    assert triggers["workflow_dispatch"]["inputs"]["signed_android_candidate"] == {
        "description": "Build Android with the fixed release signing certificate",
        "required": False,
        "default": False,
        "type": "boolean",
    }
    assert triggers["workflow_call"]["inputs"]["platform"] == {
        "description": "Native client platform set",
        "required": False,
        "default": "all",
        "type": "string",
    }
    assert "release_tag" in triggers["workflow_call"]["inputs"]
    assert triggers["workflow_call"]["inputs"]["version"]["default"] == ""
    assert triggers["workflow_call"]["inputs"]["signed_android_candidate"] == {
        "description": "Build Android with the fixed release signing certificate",
        "required": False,
        "default": False,
        "type": "boolean",
    }
    assert set(triggers["workflow_call"]["secrets"]) == {
        "ANDROID_KEYSTORE_BASE64",
        "ANDROID_KEYSTORE_PASSWORD",
        "ANDROID_KEY_ALIAS",
        "ANDROID_KEY_PASSWORD",
        "ANDROID_SIGNING_CERT_SHA256",
    }
    assert all(
        secret["required"] is False for secret in triggers["workflow_call"]["secrets"].values()
    )
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert set(jobs) == {
        "validate-version",
        "windows-nsis",
        "linux-packages",
        "macos-packages",
        "android-apk",
        "ios-simulator-app",
    }
    for job_name, runner, platform in (
        ("windows-nsis", "windows-latest", "windows"),
        ("linux-packages", "ubuntu-22.04", "linux"),
        ("macos-packages", "macos-15", "macos"),
        ("android-apk", "ubuntu-latest", "android"),
        ("ios-simulator-app", "macos-15", "ios"),
    ):
        job = jobs[job_name]
        assert job["runs-on"] == runner
        assert job["needs"] == "validate-version"
        assert "needs.validate-version.result == 'success'" in job["if"]
        assert f"inputs.platform == '{platform}'" in job["if"]


def test_client_artifact_names_are_manual_by_default_and_tagged_when_called() -> None:
    text = CLIENT_WORKFLOW.read_text()
    jobs = _workflow(CLIENT_WORKFLOW)["jobs"]

    assert "artifact_prefix=termflow" in text
    assert 'artifact_prefix="termflow-${release_tag}"' in text
    for suffix in (
        "windows-x64-nsis",
        "linux-x64",
        "macos-arm64",
        "android-arm64-apk",
        "ios-simulator-aarch64",
    ):
        assert f"${{{{ needs.validate-version.outputs.artifact_prefix }}}}-{suffix}" in text
    for required in (
        "--bundles nsis",
        "--bundles deb --ci",
        "--bundles app,dmg",
        "android build --ci --target aarch64 --apk",
        "android build --debug --ci --target aarch64 --apk",
        "ios build --debug --ci --target aarch64-sim --no-sign",
        "gen/apple/build/arm64-sim/*.app",
        "actions/upload-artifact@",
        "RUNNER_TEMP/termflow-linux",
        "RUNNER_TEMP/termflow-artifacts",
        "RUNNER_TEMP/termflow-android",
    ):
        assert required in text
    for forbidden in ("contents: write", "gh release", "softprops/action-gh-release"):
        assert forbidden not in text
    expected_paths = {
        "windows-nsis": ("bundle/nsis/*-setup.exe",),
        "linux-packages": ("${{ runner.temp }}/termflow-linux/*",),
        "macos-packages": ("${{ runner.temp }}/termflow-artifacts/*",),
        "android-apk": ("${{ runner.temp }}/termflow-android/*",),
        "ios-simulator-app": ("TermFlow-ios-simulator-aarch64.app.zip",),
    }
    for job_name, paths in expected_paths.items():
        upload = next(
            step
            for step in jobs[job_name]["steps"]
            if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        )["with"]
        assert upload["if-no-files-found"] == "error"
        assert upload["retention-days"] == (
            "${{ fromJSON(needs.validate-version.outputs.retention_days) }}"
        )
        assert all(path in upload["path"] for path in paths)


def test_linux_builds_deb_once_before_bounded_appimage_retries() -> None:
    text = CLIENT_WORKFLOW.read_text()

    deb_command = "npm run tauri:build --workspace @termflow/tauri-client -- --bundles deb --ci"
    appimage_wrapper = "scripts/release/build_linux_appimage.sh"

    assert text.count(deb_command) == 1
    assert appimage_wrapper in text
    assert "--bundles deb,appimage" not in text
    assert text.index(deb_command) < text.index(appimage_wrapper)


def test_every_native_runner_materializes_before_reading_package_manifests() -> None:
    workflow = _workflow(CLIENT_WORKFLOW)

    for job_name in (
        "windows-nsis",
        "linux-packages",
        "macos-packages",
        "android-apk",
        "ios-simulator-app",
    ):
        steps = workflow["jobs"][job_name]["steps"]
        materialize = next(
            index
            for index, step in enumerate(steps)
            if "scripts/release/prepare_version.py" in str(step.get("run", ""))
        )
        rust_cache = next(
            index
            for index, step in enumerate(steps)
            if str(step.get("uses", "")).startswith("Swatinem/rust-cache@")
        )
        npm_install = next(
            index
            for index, step in enumerate(steps)
            if str(step.get("run", "")).strip() == "npm ci"
        )
        assert materialize < rust_cache
        assert materialize < npm_install


def test_android_release_is_signed_verified_and_iconized() -> None:
    workflow = _workflow(CLIENT_WORKFLOW)
    validate = workflow["jobs"]["validate-version"]
    assert validate["outputs"]["android_release_build"] == (
        "${{ steps.version.outputs.android_release_build }}"
    )

    job = workflow["jobs"]["android-apk"]
    assert job["name"] == "Android arm64 · APK"
    steps = job["steps"]
    init = _step_index(steps, "android init --ci")
    system_bars = _step_index(steps, "configure_android_system_bars.py")
    icon = _step_index(steps, "icon app-icon-mobile.svg")
    signing = _step_index(steps, "configure_android_signing.py")
    release_build = _step_index(steps, "android build --ci --target aarch64 --apk")
    resolve = _step_index(steps, "apk_path=")
    verify = _step_index(steps, "verify_android_apk.py")
    upload = _step_index_by_action(steps, "actions/upload-artifact@")
    cleanup = _step_index(steps, 'rm -f "$RUNNER_TEMP/termflow-android-release.jks"')

    assert init < system_bars < icon < signing < release_build < resolve < verify < upload < cleanup
    assert steps[signing]["if"] == (
        "${{ needs.validate-version.outputs.android_release_build == 'true' }}"
    )
    assert steps[release_build]["if"] == (
        "${{ needs.validate-version.outputs.android_release_build == 'true' }}"
    )
    debug_build = _step_index(steps, "android build --debug --ci --target aarch64 --apk")
    assert steps[debug_build]["if"] == (
        "${{ needs.validate-version.outputs.android_release_build != 'true' }}"
    )
    assert steps[cleanup]["if"] == "${{ always() }}"

    text = CLIENT_WORKFLOW.read_text()
    for required in (
        "ANDROID_KEYSTORE_BASE64",
        "ANDROID_KEYSTORE_PASSWORD",
        "ANDROID_KEY_ALIAS",
        "ANDROID_KEY_PASSWORD",
        "ANDROID_SIGNING_CERT_SHA256",
        (
            "::warning::Android signing secrets not configured; "
            "falling back to unsigned/debug APK build"
        ),
        "*-release.apk",
        "*-debug.apk",
        "TermFlow-${TERMFLOW_BUILD_VERSION}-android-arm64.apk",
        "--expected-cert-sha256",
    ):
        assert required in text


def test_ci_workflow_enforces_strict_ci_vs_cd_separation() -> None:
    """PR/push CI runs only fast deterministic checks; packaging stays in CD workflows."""
    workflow = _workflow(CI_WORKFLOW)
    triggers = workflow[True]
    jobs = workflow["jobs"]
    text = CI_WORKFLOW.read_text()

    assert set(triggers) == {"push", "pull_request"}
    assert set(jobs) == {"verify-clients", "verify-python", "verify-rust", "verify-compose"}
    for forbidden_job in (
        "node-install-acceptance",
        "verify-image",
        "tauri-desktop-unsigned",
        "tauri-android-unsigned",
        "tauri-ios-unsigned",
    ):
        assert forbidden_job not in jobs
    for forbidden_command in (
        "verify_node_bundle.sh",
        "build-control-plane-image.sh",
        "build-node-image.sh",
        "tauri:build",
        "android build",
        "ios build",
        "docker/build-push-action",
    ):
        assert forbidden_command not in text
    for required_check in (
        "tests/test_architecture_boundaries.py",
        "npm run contracts:check",
        "cargo fmt",
        "cargo clippy",
        "cargo test",
        "deploy/compose.yaml config --quiet",
        "deploy/compose.agent-live.yaml config --quiet",
        "deploy/compose.totp-secret.yaml config --quiet",
        "deploy/compose.release.yaml config --quiet",
    ):
        assert required_check in text


def test_packaging_workflows_do_not_use_unix_null_device_redirection() -> None:
    """Materialization steps must run on both Bash and PowerShell runners."""

    for path in (NODE_WORKFLOW, CONTROL_PLANE_WORKFLOW, CLIENT_WORKFLOW):
        assert ">/dev/null" not in path.read_text()
