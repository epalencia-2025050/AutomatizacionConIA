"""Activación privada de roles y servicios desde la cuenta local de Windows."""
import os
import secrets
import sys
import tkinter as tk
from tkinter import ttk, messagebox
import yaml
from keyring.backends.Windows import WinVaultKeyring
from .company import Company, ROOT, companies
from .odoo import Odoo
from .store import database, audit


def update(c, **changes):
    path = ROOT / "config/empresas.yaml"
    with c.lock():
        rows = yaml.safe_load(path.read_text("utf8"))
        row, = [r for r in rows if r["code"] == c.code]
        if Company(**row) != c:
            raise ValueError("Configuración modificada")
        row.update(changes)
        new = Company(**row)
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(rows, sort_keys=False, allow_unicode=True), encoding="utf8")
        os.replace(tmp, path)
        with database(new) as db:
            audit(db, "LOCAL", "config", ",".join(changes))


def main():
    code = sys.argv[1]
    c = companies()[code]
    vault = WinVaultKeyring()
    prefix = "FEL."+code+"."
    root = tk.Tk()
    root.title("Activación del agente FEL")
    root.attributes("-topmost", True)
    root.after(1800, lambda: root.attributes("-topmost", False))
    box = ttk.Frame(root, padding=18)
    box.pack()
    status = tk.StringVar(value="Las claves de rol están listas. Completa los accesos pendientes.")
    def label(text):
        ttk.Label(box, text=text, wraplength=570).pack(anchor="w", pady=(6,2))
    def field(title, private=True):
        label(title)
        entry = ttk.Entry(box, width=64, show="*" if private else "")
        entry.pack(fill="x")
        return entry
    def copy(role):
        root.clipboard_clear()
        root.clipboard_append(c.secret(role))
        status.set("Acceso copiado. Pégalo en Acceso del panel FEL y reemplaza después el portapapeles.")
    label(f"{c.name} · NIT {c.nit} · Empresa {code}")
    label("1. Copia el acceso que necesitas para el panel")
    bar = ttk.Frame(box)
    bar.pack(fill="x")
    for role, title in [("READER","Consulta"),("OPERATOR","Operación"),("REVIEWER","Revisión")]:
        if not vault.get_password(prefix+role, "agent"):
            vault.set_password(prefix+role, "agent", secrets.token_urlsafe(32))
        if c.role(c.secret(role)) != role:
            raise PermissionError
        ttk.Button(bar,text=title,command=lambda r=role: copy(r)).pack(side="left",padx=3)
    password = field("2. Contraseña de Agencia Virtual SAT")
    def save(name, entry):
        value = entry.get()
        if value:
            vault.set_password(prefix+name, "agent", value)
            entry.delete(0, "end")
        return companies()[code].secret(name)
    def run(fn):
        try:
            fn()
        except Exception as exc:
            status.set(f"Operación incompleta ({type(exc).__name__}). Revisa los campos, el NIT, la conexión y los permisos.")
    def sat():
        save("SAT_PASSWORD",password)
        update(companies()[code],sat_authorized=True)
        status.set("SAT habilitada. Prueba «Descarga las facturas de esta semana» con Operación y completa MFA.")
    ttk.Button(box,text="Guardar en Windows y habilitar SAT",command=lambda:run(sat)).pack(anchor="w",pady=5)
    label("3. Odoo · "+c.url+" · Base "+c.database)
    user = field("Correo de acceso Odoo")
    key = field("Clave de API de Odoo")
    def connect():
        save("ODOO_USER",user)
        save("ODOO_KEY",key)
        active = companies()[code]
        gateway = Odoo(active, discover=True)
        gateway.preflight()
        gateway.rows("product.product", [["company_id","in",[False,gateway.cid]]], ["name"],1)
        update(active,company_id=gateway.cid)
        status.set(f"Odoo verificado para la compañía {gateway.cid}. Completa el mapeo contable.")
    ttk.Button(box,text="Guardar y verificar Odoo sin crear facturas",command=lambda:run(connect)).pack(anchor="w",pady=5)
    units = field("4. Unidades FEL y sus ID de Odoo, separadas por coma (código=ID)",False)
    tax = field("ID de IVA de compras incluido en precio",False)
    def activate():
        active = companies()[code]
        if not active.sat_authorized or not active.company_id:
            status.set("Primero habilita SAT y verifica Odoo.")
            return
        active.secret("SAT_PASSWORD")
        gateway = Odoo(active)
        gateway.preflight()
        mapping = {}
        for pair in units.get().split(","):
            unit, number = pair.strip().split("=")
            mapping[unit.strip()] = gateway.one("uom.uom",[["id","=",int(number)]],["name"])["id"]
        iva = gateway.one("account.tax",[["id","=",int(tax.get())],["company_id","=",gateway.cid],
                          ["type_tax_use","=","purchase"],["price_include","=",True]],["name"])
        if not messagebox.askyesno("Activar borradores", "Verifica la prueba SAT y los mapeos. IVA: "+iva["name"]+
                ". ¿Activar borradores y calendario? Gemini recibirá descripciones y candidatos cuando haya dudas."):
            return
        update(active,units=mapping,taxes={"IVA":iva["id"]},upload=True,enabled=True)
        status.set("Borradores y calendario habilitados. Comprueba la tarea FEL-Agente en Windows.")
    ttk.Button(box,text="Verificar mapeos y activar borradores y calendario",command=lambda:run(activate)).pack(anchor="w",pady=6)
    ttk.Label(box,textvariable=status,wraplength=540,foreground="#07594a").pack(anchor="w",pady=10)
    root.mainloop()


if __name__ == "__main__":
    main()
