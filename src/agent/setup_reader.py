"""Acceso de lectura para la primera configuración local."""
import secrets
import sys
import tkinter as tk
from tkinter import ttk
from keyring.backends.Windows import WinVaultKeyring
from .company import companies


def main():
    c = companies()[sys.argv[1]]
    vault = WinVaultKeyring()
    role = "OPERATOR" if "--operator" in sys.argv else "READER"
    label = "operación" if role == "OPERATOR" else "consulta"
    service = f"FEL.{c.code}.{role}"
    key = vault.get_password(service, "agent")
    if not key:
        if role != "READER":
            raise PermissionError
        vault.set_password(service, "agent", secrets.token_urlsafe(32))
    key = c.secret(role)
    if c.role(key) != role:
        raise PermissionError
    root = tk.Tk()
    root.title("Agente FEL · Acceso de "+label)
    root.attributes("-topmost", True)
    root.after(1800, lambda: root.attributes("-topmost", False))
    frame = ttk.Frame(root, padding=24)
    frame.pack()
    ttk.Label(frame, text=f"{c.name} · Empresa {c.code}").pack(anchor="w")
    ttk.Label(frame, text="Copia esta clave en el campo Acceso del panel FEL. No la compartas.").pack(pady=10)
    entry = ttk.Entry(frame, width=48, show="*")
    entry.insert(0, key)
    entry.configure(state="readonly")
    entry.pack(fill="x")
    def copy():
        root.clipboard_clear()
        root.clipboard_append(key)
        button.configure(text="Copiada · Pega en Acceso con Ctrl + V")
    button = ttk.Button(frame, text="Copiar clave de "+label, command=copy)
    button.pack(pady=12)
    root.mainloop()


if __name__ == "__main__":
    main()
