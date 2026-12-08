"""Prepare local Langfuse credentials without printing or regenerating existing secrets."""

import secrets
from pathlib import Path
from shutil import copyfile
from uuid import uuid4

from dotenv import dotenv_values, set_key

LAB_DIR = Path(__file__).resolve().parents[1]


def main() -> None:
    infrastructure_env = LAB_DIR / ".env"
    if not infrastructure_env.exists():
        copyfile(LAB_DIR / ".env.example", infrastructure_env)

    values = dotenv_values(infrastructure_env, interpolate=False)
    defaults = {
        "LANGFUSE_ENABLED": "true",
        "LF_POSTGRES_PASSWORD": secrets.token_hex(32),
        "LF_CLICKHOUSE_PASSWORD": secrets.token_hex(32),
        "LF_REDIS_PASSWORD": secrets.token_hex(32),
        "LF_MINIO_PASSWORD": secrets.token_hex(32),
        "LF_SALT": secrets.token_hex(32),
        "LF_ENCRYPTION_KEY": secrets.token_hex(32),
        "LF_NEXTAUTH_SECRET": secrets.token_hex(32),
        "LF_PROJECT_PUBLIC_KEY": f"pk-lf-{uuid4()}",
        "LF_PROJECT_SECRET_KEY": f"sk-lf-{uuid4()}",
        "LF_USER_EMAIL": "student@lab1.local",
        "LF_USER_PASSWORD": secrets.token_urlsafe(32),
    }
    for key, default in defaults.items():
        if not values.get(key):
            set_key(infrastructure_env, key, default, quote_mode="never")
            values[key] = default

    agent_env = LAB_DIR / "file_organizer/.env"
    if not agent_env.exists():
        copyfile(agent_env.with_name(".env.example"), agent_env)

    settings = {
        "LANGFUSE_ENABLED": values["LANGFUSE_ENABLED"],
        "LANGFUSE_BASE_URL": "http://localhost:3000",
        "LANGFUSE_PUBLIC_KEY": values["LF_PROJECT_PUBLIC_KEY"],
        "LANGFUSE_SECRET_KEY": values["LF_PROJECT_SECRET_KEY"],
    }
    for key, value in settings.items():
        assert value is not None
        set_key(agent_env, key, value, quote_mode="never")

    print("Prepared lab1/.env and local Langfuse settings in file_organizer/.env.")
    print("Existing infrastructure secrets and other agent settings were preserved.")
    print("UI: http://localhost:3000. Login: LF_USER_EMAIL / LF_USER_PASSWORD in lab1/.env.")
    print("Start services: docker compose up -d --wait --wait-timeout 300")


if __name__ == "__main__":
    main()
