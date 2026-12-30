"""Mint a local development JWT for exercising role-protected endpoints.

Example:
    uv run python scripts/issue_token.py --subject demo_client --role api_client
"""

from __future__ import annotations

import argparse

from app.core.enums import Role
from app.core.security import create_access_token


def main() -> None:
    parser = argparse.ArgumentParser(description="Issue a local development access token.")
    parser.add_argument("--subject", default="demo_user")
    parser.add_argument(
        "--role", choices=[role.value for role in Role], default=Role.API_CLIENT.value
    )
    parser.add_argument("--minutes", type=int, default=None)
    args = parser.parse_args()

    token = create_access_token(args.subject, Role(args.role), expires_minutes=args.minutes)
    print(token)


if __name__ == "__main__":
    main()
