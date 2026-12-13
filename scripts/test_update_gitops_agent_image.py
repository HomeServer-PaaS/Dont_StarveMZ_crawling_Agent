import tempfile
import unittest
from pathlib import Path

from update_gitops_agent_image import IMAGE, update_overlay

TAG = "a1b2c3d"
DIGEST = "sha256:" + "a" * 64


class UpdateGitOpsAgentImageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.overlay = Path(self.temp.name)
        (self.overlay / "agent.yaml").write_text(
            "apiVersion: apps/v1\nkind: Deployment\nspec:\n  template:\n    spec:\n"
            "      containers:\n        - name: crawler-agent\n"
            f"          image: {IMAGE}\n",
            encoding="utf-8",
        )
        self._write_kustomization("agent.yaml")

    def _write_kustomization(self, resource: str) -> None:
        (self.overlay / "kustomization.yaml").write_text(
            f"resources:\n  - api.yaml\n  - {resource}\nimages:\n  - name: {IMAGE}\n"
            "    newTag: pending\n  - name: ghcr.io/homeserver-paas/dont-starve-mz-web\n"
            "    newTag: original\n",
            encoding="utf-8",
        )

    def _use_cronjob(self) -> None:
        (self.overlay / "agent.yaml").unlink()
        (self.overlay / "cronjob.yaml").write_text(
            "apiVersion: batch/v1\nkind: CronJob\nspec:\n  jobTemplate:\n"
            "    spec:\n      template:\n        spec:\n          containers:\n"
            "            - name: crawler-agent\n"
            f"              image: {IMAGE}\n",
            encoding="utf-8",
        )
        self._write_kustomization("cronjob.yaml")

    def test_add_digest_and_preserve_other_image(self) -> None:
        self.assertTrue(update_overlay(self.overlay, TAG, DIGEST))
        text = (self.overlay / "kustomization.yaml").read_text(encoding="utf-8")
        self.assertIn(f"newTag: {TAG}\n    digest: {DIGEST}", text)
        self.assertIn("dont-starve-mz-web\n    newTag: original", text)
        self.assertFalse(update_overlay(self.overlay, TAG, DIGEST))

    def test_update_existing_digest(self) -> None:
        update_overlay(self.overlay, TAG, DIGEST)
        next_digest = "sha256:" + "b" * 64
        self.assertTrue(update_overlay(self.overlay, "b1b2c3d", next_digest))
        text = (self.overlay / "kustomization.yaml").read_text(encoding="utf-8")
        self.assertNotIn(DIGEST, text)
        self.assertIn(next_digest, text)

    def test_update_cronjob_image(self) -> None:
        self._use_cronjob()

        self.assertTrue(update_overlay(self.overlay, TAG, DIGEST))

        text = (self.overlay / "kustomization.yaml").read_text(encoding="utf-8")
        self.assertIn("- cronjob.yaml", text)
        self.assertIn(f"newTag: {TAG}\n    digest: {DIGEST}", text)
        self.assertFalse(update_overlay(self.overlay, TAG, DIGEST))

    def test_missing_workload_fails_without_change(self) -> None:
        (self.overlay / "agent.yaml").unlink()
        manifest = self.overlay / "kustomization.yaml"
        original = manifest.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must already exist"):
            update_overlay(self.overlay, TAG, DIGEST)
        self.assertEqual(manifest.read_text(encoding="utf-8"), original)

    def test_multiple_workloads_fail_without_change(self) -> None:
        self._use_cronjob()
        (self.overlay / "agent.yaml").write_text("kind: Deployment\n", encoding="utf-8")
        manifest = self.overlay / "kustomization.yaml"
        original = manifest.read_text(encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "exactly one crawler Deployment or CronJob"):
            update_overlay(self.overlay, TAG, DIGEST)

        self.assertEqual(manifest.read_text(encoding="utf-8"), original)

    def test_missing_overlay_fails_without_workload_change(self) -> None:
        (self.overlay / "kustomization.yaml").unlink()
        workload = (self.overlay / "agent.yaml").read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must already exist"):
            update_overlay(self.overlay, TAG, DIGEST)
        self.assertEqual((self.overlay / "agent.yaml").read_text(encoding="utf-8"), workload)

    def test_invalid_tag_and_digest_fail(self) -> None:
        for tag, digest in [("latest", DIGEST), (TAG, "sha256:invalid")]:
            with self.subTest(tag=tag, digest=digest), self.assertRaises(ValueError):
                update_overlay(self.overlay, tag, digest)

    def test_missing_or_duplicate_image_fails_without_change(self) -> None:
        manifest = self.overlay / "kustomization.yaml"
        original = manifest.read_text(encoding="utf-8")
        for content in [original.replace(IMAGE, "other"), original + f"  - name: {IMAGE}\n"]:
            manifest.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exactly one crawler image"):
                update_overlay(self.overlay, TAG, DIGEST)
            self.assertEqual(manifest.read_text(encoding="utf-8"), content)

    def test_wrong_workload_image_fails_without_change(self) -> None:
        workload = self.overlay / "agent.yaml"
        workload.write_text(
            "kind: Deployment\nspec:\n  image: ghcr.io/other/agent\n",
            encoding="utf-8",
        )
        manifest = self.overlay / "kustomization.yaml"
        original = manifest.read_text(encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "expected untagged image"):
            update_overlay(self.overlay, TAG, DIGEST)

        self.assertEqual(manifest.read_text(encoding="utf-8"), original)

    def test_missing_resource_or_tag_fails(self) -> None:
        manifest = self.overlay / "kustomization.yaml"
        original = manifest.read_text(encoding="utf-8")
        for content in [
            original.replace("  - agent.yaml\n", ""),
            original.replace("newTag", "tag"),
        ]:
            manifest.write_text(content, encoding="utf-8")
            with self.assertRaises(ValueError):
                update_overlay(self.overlay, TAG, DIGEST)


if __name__ == "__main__":
    unittest.main()
