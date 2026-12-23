"""
Pide a Oracle Cloud la máquina ARM gratis (VM.Standard.A1.Flex, 2 OCPU / 12 GB, 200 GB) cada minuto hasta que haya
capacidad en Madrid. Corre en GitHub Actions, así sigue con el PC apagado. Para en la primera que se cree y abre un
Issue en el repo para avisar por correo. Si la máquina ya existe, no hace nada: nunca crea dos.

Todo lo sensible viene de los Secrets del repo, nunca del código.
"""
import os
import sys
import time
import json
import urllib.request

import oci

INTERVALO = 60            # segundos entre peticiones (lo pidió Elier)
ESPERA_429 = 120          # si Oracle dice «Too many requests»
COMPROBAR_CADA = 10       # cada cuántos intentos mirar si ya existe
DURACION = int(os.environ.get("DURACION_MIN", "345")) * 60
NOMBRE = "seedance-servidor"

env = os.environ
config = {
    "user": env["OCI_USER"],
    "tenancy": env["OCI_TENANCY"],
    "fingerprint": env["OCI_FINGERPRINT"],
    "key_content": env["OCI_KEY"],
    "region": env.get("OCI_REGION", "eu-madrid-1"),
}
oci.config.validate_config(config)
sin_reintentos = oci.retry.NoneRetryStrategy()
compute = oci.core.ComputeClient(config, retry_strategy=sin_reintentos)
red = oci.core.VirtualNetworkClient(config, retry_strategy=sin_reintentos)
T = env["OCI_TENANCY"]


def log(texto):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), texto, flush=True)


def existente():
    vivas = [i for i in compute.list_instances(compartment_id=T, display_name=NOMBRE).data
             if i.lifecycle_state in ("PROVISIONING", "STARTING", "RUNNING")]
    return vivas[0] if vivas else None


def ip_publica(instancia_id):
    for _ in range(40):
        adjuntos = compute.list_vnic_attachments(compartment_id=T, instance_id=instancia_id).data
        for a in adjuntos:
            if a.lifecycle_state == "ATTACHED":
                ip = red.get_vnic(a.vnic_id).data.public_ip
                if ip:
                    return ip
        time.sleep(15)
    return None


def avisar(instancia, ip):
    repo, token = env.get("GITHUB_REPOSITORY"), env.get("GITHUB_TOKEN")
    if not repo or not token:
        return
    cuerpo = json.dumps({
        "title": f"Servidor Oracle creado: {ip or 'IP pendiente'}",
        "body": f"La máquina **{NOMBRE}** ya existe.\n\n- IP pública: `{ip}`\n- OCID: `{instancia.id}`\n"
                f"- Forma: {instancia.shape} ({instancia.shape_config.ocpus:g} OCPU, {instancia.shape_config.memory_in_gbs:g} GB)\n\n"
                "El reintento ya no creará otra. Dile a Claude que siga con la instalación.",
    }).encode()
    pedido = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues", data=cuerpo, method="POST",
                                    headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    urllib.request.urlopen(pedido, timeout=30).read()


def terminar(instancia):
    ip = ip_publica(instancia.id)
    log(f"MÁQUINA LISTA: {instancia.id} IP {ip}")
    avisar(instancia, ip)


detalles = oci.core.models.LaunchInstanceDetails(
    availability_domain=env["OCI_AD"],
    compartment_id=T,
    display_name=NOMBRE,
    shape="VM.Standard.A1.Flex",
    shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=2, memory_in_gbs=12),
    source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=env["OCI_IMAGE"], boot_volume_size_in_gbs=200),
    create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=env["OCI_SUBNET"], assign_public_ip=True),
    metadata={"ssh_authorized_keys": env["SSH_PUBKEY"]},
)

ya = existente()
if ya:
    log(f"Ya existe ({ya.lifecycle_state}); no se pide otra.")
    sys.exit(0)

fin = time.time() + DURACION
n = 0
while time.time() < fin:
    n += 1
    if n % COMPROBAR_CADA == 0:
        ya = existente()
        if ya:
            log("Ya existe (creada en otro intento).")
            sys.exit(0)
    try:
        instancia = compute.launch_instance(detalles).data
        log(f"Intento {n}: CREADA")
        terminar(instancia)
        sys.exit(0)
    except oci.exceptions.ServiceError as e:
        texto = f"{e.status} {e.code}: {e.message}"
        if e.status == 429:
            log(f"Intento {n}: demasiadas peticiones, espera {ESPERA_429} s")
            time.sleep(ESPERA_429)
            continue
        if e.status == 500 or "capacity" in str(e.message).lower():
            log(f"Intento {n}: sin capacidad ({texto[:80]})")
        elif e.status == 400 and "LimitExceeded" in str(e.code):
            log(f"Intento {n}: límite de la cuenta ({texto[:120]}); ¿ya hay una máquina?")
            if existente():
                sys.exit(0)
        else:
            log(f"Intento {n}: ERROR inesperado, se para: {texto}")
            sys.exit(1)
    except Exception as e:  # red de GitHub, etc.: se sigue
        log(f"Intento {n}: fallo de red ({e}); se sigue")
    time.sleep(INTERVALO)
log("Fin de esta ejecución sin máquina; se lanza el relevo.")
# Solo aquí (acabó el tiempo sin máquina) se pide el relevo: con máquina, «ya existe» o error, no.
if os.environ.get("GITHUB_OUTPUT"):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as salida:
        salida.write("seguir=1\n")
