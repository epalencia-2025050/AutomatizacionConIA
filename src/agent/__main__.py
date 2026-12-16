import argparse
from getpass import getpass
import json
import logging
import sys
import re
from .company import companies
from .engine import execute
from .odoo import Odoo


def main():
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["tick", "check", "secret", "resume"])
    parser.add_argument("code", nargs="?")
    parser.add_argument("key", nargs="?", choices=["SAT_PASSWORD", "ODOO_USER", "ODOO_KEY",
                                                   "CLAUDE", "GEMINI", "READER", "OPERATOR", "REVIEWER"])
    args = parser.parse_args()
    config = companies()
    if args.action == "tick":
        status = 0
        for company in config.values():
            if not company.enabled:
                continue
            try:
                report = execute(company, "tick", role="SYSTEM")
                if report and "run" in report:
                    print(json.dumps(report))
                    status |= int(report["state"] not in ("ok", "local"))
            except Exception as exc:
                print(company.code, type(exc).__name__)
                status = 1
        return status
    c = config[args.code]
    if args.action == "secret":
        from keyring.backends.Windows import WinVaultKeyring
        val = getpass("Valor privado: ")
        if not args.key or not val or (args.key in ("READER", "OPERATOR", "REVIEWER") and
                                      not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", val)):
            raise ValueError
        WinVaultKeyring().set_password("FEL."+c.code+"."+args.key, "agent", val)
    elif args.action == "check":
        gateway = Odoo(c)
        gateway.preflight()
        print("Odoo", gateway.version, "Productos accesibles", len(gateway.catalog()))
    else:
        if c.role(getpass("Acceso: ")) != "OPERATOR":
            raise PermissionError
        print(json.dumps(execute(c, "resume")))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.exit("No se completó la operación. " + type(exc).__name__)
