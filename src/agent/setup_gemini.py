"""Configuración interactiva de Gemini para Windows."""
import re
import tkinter as tk
from tkinter import ttk, messagebox
from keyring.backends.Windows import WinVaultKeyring
from .gemini import classify, models


def main():
    root = tk.Tk()
    root.title("Agente FEL · Configurar Gemini")
    root.attributes("-topmost", True)
    root.after(1500, lambda: root.attributes("-topmost", False))
    box = ttk.Frame(root, padding=24)
    box.pack(fill="both", expand=True)
    def label(text):
        ttk.Label(box, text=text, wraplength=480).pack(anchor="w", pady=(10, 4))
    label("Código de empresa · Usa el mismo en empresas.yaml")
    code = ttk.Entry(box)
    code.insert(0, "EMPRESA")
    code.pack(fill="x")
    label("Clave de Gemini · Solo se enviará a Google para validarla")
    secret = ttk.Entry(box, show="*", width=62)
    secret.pack(fill="x")
    secret.focus_set()
    status = tk.StringVar()
    def report(text):
        status.set(text)
        root.update_idletasks()
    def load():
        choice.set("")
        try:
            report("Consultando modelos de Google…")
            names = models(secret.get().strip())
            if not names:
                raise ValueError
            choice.configure(values=names)
            choice.current(0)
            report("Selecciona el modelo que deseas probar.")
        except Exception as exc:
            failure(exc)
    def failure(exc):
        number = exc.args[0] if isinstance(exc, ConnectionError) and exc.args and type(exc.args[0]) is int else None
        report(f"Google respondió HTTP {number}. Revisa permisos, modelo y cuota." if number
               else "No se completó la operación. Revisa clave, conexión y modelo.")
    def save():
        company = code.get().strip().upper()
        key, model = secret.get().strip(), choice.get()
        if not re.fullmatch("[A-Z][A-Z0-9_]{0,30}", company) or not key or not model:
            report("Revisa el código, la clave y la selección de modelo.")
            return
        try:
            service = f"FEL.{company}.GEMINI"
            vault = WinVaultKeyring()
            if vault.get_password(service, "agent") and not messagebox.askyesno(
                    "Gemini", "¿Reemplazar la clave guardada para esta empresa?"):
                return
            report("Validando la clasificación con datos ficticios…")
            answer = classify(key, model, "Cable USB", [
                {"name":"Cable USB", "category":"Accesorios"},
                {"name":"Silla", "category":"Muebles"}])
            if answer["index"] != 0:
                raise ValueError
            vault.set_password(service, "agent", key)
            if vault.get_password(service, "agent") != key:
                raise ValueError
            secret.delete(0, "end")
            report(f"Clave verificada y guardada para {company}. En empresas.yaml usa model: {model}")
        except Exception as exc:
            failure(exc)
    ttk.Button(box, text="1. Consultar modelos", command=load).pack(anchor="w", pady=10)
    choice = ttk.Combobox(box, state="readonly")
    choice.pack(fill="x")
    label("La prueba usa dos productos ficticios y puede consumir cuota. No activa la automatización.")
    ttk.Button(box, text="2. Probar y guardar en Windows", command=save).pack(anchor="w")
    ttk.Label(box, textvariable=status, wraplength=480, foreground="#07594a").pack(anchor="w", pady=12)
    root.mainloop()


if __name__ == "__main__":
    main()
