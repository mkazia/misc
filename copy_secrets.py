"""
Copy workspace secrets (scopes, secret values, and ACLs) from a source Databricks
workspace to a target workspace.

Notes:
  - Only Databricks-backed scopes can have their values copied. Azure Key Vault-backed
    scopes are pointers to a KV; this script recreates the pointer in the target, but
    the target workspace must have independent access to the same KV for lookups.
  - Secret values round-trip via base64 (bytes_value), so binary secrets are preserved.
  - Existing scopes in the target are reused; existing keys are overwritten.

Usage:
    export SOURCE_DATABRICKS_HOST="https://source-workspace.cloud.databricks.com"
    export SOURCE_DATABRICKS_TOKEN="dapi..."
    export TARGET_DATABRICKS_HOST="https://target-workspace.cloud.databricks.com"
    export TARGET_DATABRICKS_TOKEN="dapi..."

    python copy_secrets.py              # copy everything
    python copy_secrets.py --dry-run    # show what would happen
    python copy_secrets.py --no-acls    # skip ACL copy
"""

import os
import sys

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.workspace import ScopeBackendType


def get_source_client() -> WorkspaceClient:
    return WorkspaceClient(
        host=os.environ["SOURCE_DATABRICKS_HOST"],
        token=os.environ["SOURCE_DATABRICKS_TOKEN"],
    )


def get_target_client() -> WorkspaceClient:
    return WorkspaceClient(
        host=os.environ["TARGET_DATABRICKS_HOST"],
        token=os.environ["TARGET_DATABRICKS_TOKEN"],
    )


def copy_secrets(
    source: WorkspaceClient = None,
    target: WorkspaceClient = None,
    dry_run: bool = False,
    copy_acls: bool = True,
):
    if source is None:
        source = get_source_client()
    if target is None:
        target = get_target_client()

    source_scopes = list(source.secrets.list_scopes())
    print(f"Found {len(source_scopes)} secret scope(s) in source workspace.\n")

    existing_target_scopes = {s.name for s in target.secrets.list_scopes()}

    scopes_created = 0
    scopes_reused = 0
    secrets_copied = 0
    secrets_skipped = 0
    acls_copied = 0

    for scope in source_scopes:
        is_kv = scope.backend_type == ScopeBackendType.AZURE_KEYVAULT

        # 1. Ensure scope exists in target
        if scope.name in existing_target_scopes:
            print(f"SCOPE exists (reusing): {scope.name}")
            scopes_reused += 1
        else:
            if dry_run:
                print(f"DRY RUN - would create scope: {scope.name} ({scope.backend_type})")
            else:
                target.secrets.create_scope(
                    scope=scope.name,
                    scope_backend_type=scope.backend_type,
                    backend_azure_keyvault=scope.keyvault_metadata if is_kv else None,
                )
                print(f"SCOPE created: {scope.name} ({scope.backend_type})")
            scopes_created += 1

        # 2. Copy secret values (Databricks-backed only — KV values live in Azure)
        if is_kv:
            print(f"  (skipping values: Azure Key Vault-backed scope)")
        else:
            keys = list(source.secrets.list_secrets(scope=scope.name))
            for meta in keys:
                if dry_run:
                    print(f"  DRY RUN - would copy secret: {scope.name}/{meta.key}")
                    secrets_copied += 1
                    continue

                try:
                    secret = source.secrets.get_secret(scope=scope.name, key=meta.key)
                except Exception as e:
                    print(f"  SKIP {scope.name}/{meta.key}: cannot read ({e})")
                    secrets_skipped += 1
                    continue

                # get_secret returns value base64-encoded; pass it straight back via
                # bytes_value so the target decodes and stores the original bytes.
                target.secrets.put_secret(
                    scope=scope.name,
                    key=meta.key,
                    bytes_value=secret.value,
                )
                print(f"  SECRET copied: {scope.name}/{meta.key}")
                secrets_copied += 1

        # 3. Copy ACLs
        if copy_acls:
            for acl in source.secrets.list_acls(scope=scope.name):
                if dry_run:
                    print(f"  DRY RUN - would put ACL: {scope.name} {acl.principal}={acl.permission}")
                    acls_copied += 1
                    continue
                try:
                    target.secrets.put_acl(
                        scope=scope.name,
                        principal=acl.principal,
                        permission=acl.permission,
                    )
                    print(f"  ACL copied: {scope.name} {acl.principal}={acl.permission}")
                    acls_copied += 1
                except Exception as e:
                    # Principals may not exist in the target workspace
                    print(f"  SKIP ACL {scope.name} {acl.principal}: {e}")

    print(f"\n--- Summary ---")
    print(f"Scopes created: {scopes_created}")
    print(f"Scopes reused:  {scopes_reused}")
    print(f"Secrets copied: {secrets_copied}")
    print(f"Secrets skipped:{secrets_skipped}")
    if copy_acls:
        print(f"ACLs copied:    {acls_copied}")


if __name__ == "__main__":
    dry_run = "--dry-run" in sys.argv
    copy_acls = "--no-acls" not in sys.argv
    if dry_run:
        print("=== DRY RUN MODE ===\n")
    copy_secrets(dry_run=dry_run, copy_acls=copy_acls)
