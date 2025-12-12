#!/usr/bin/env python3
"""
Password obfuscation utility for Redis Enterprise Usage Reporter.

This script generates base64-encoded passwords for use in config.json.
The password input is hidden from the screen for security.

Note: This is obfuscation, not encryption. It prevents casual viewing
of passwords but is not a strong security measure. Ensure config.json
has appropriate file permissions (e.g., chmod 600).
"""

import base64
import getpass
import sys


def obfuscate_password(password: str) -> str:
    """Encode password to base64."""
    return base64.b64encode(password.encode('utf-8')).decode('utf-8')


def deobfuscate_password(obfuscated: str) -> str:
    """Decode base64 password."""
    return base64.b64decode(obfuscated.encode('utf-8')).decode('utf-8')


def main():
    """Main entry point."""
    print("Redis Enterprise Usage Reporter - Password Obfuscation Utility")
    print("=" * 60)
    print()
    
    try:
        password = getpass.getpass("Enter password to obfuscate (hidden): ")
        
        if not password:
            print("Error: Password cannot be empty.", file=sys.stderr)
            sys.exit(1)
        
        confirm = getpass.getpass("Confirm password (hidden): ")
        
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            sys.exit(1)
        
        obfuscated = obfuscate_password(password)
        
        print()
        print("Obfuscated password (copy this to config.json):")
        print(obfuscated)
        print()
        print("Use this value for 'password_obfuscated' in your configuration.")
        
    except KeyboardInterrupt:
        print("\nOperation cancelled.")
        sys.exit(1)


if __name__ == "__main__":
    main()

