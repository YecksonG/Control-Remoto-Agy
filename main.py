import socket
import qrcode
from fastapi import FastAPI
from fastapi.responses import FileResponse
import threading

# Intentamos importar pyngrok para túneles públicos
try:
    from pyngrok import ngrok
    NGROK_AVAILABLE = True
except ImportError:
    NGROK_AVAILABLE = False

app = FastAPI(title="Control Remoto Agy")

def get_local_ip():
    """Obtiene la IP local de la máquina en la red."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def generate_qr(url: str, is_public: bool):
    """Genera un código QR en la consola."""
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    
    tipo = "GLOBAL (Internet)" if is_public else "LOCAL (Solo WiFi)"
    print("\n" + "="*60)
    print(f" Conexión {tipo}:")
    print(f" Escanea este código para conectarte desde tu móvil:")
    print(f" URL: {url}")
    print("="*60 + "\n")
    qr.print_ascii()

def setup_tunnel_and_qr():
    port = 8000
    is_public = False
    url = f"http://{get_local_ip()}:{port}"
    
    if NGROK_AVAILABLE:
        try:
            print("Abriendo túnel seguro hacia Internet con ngrok...")
            # Iniciamos el túnel de ngrok
            public_url = ngrok.connect(port).public_url
            url = public_url
            is_public = True
        except Exception as e:
            print(f"Nota: ngrok requiere configuración de AuthToken para funcionar o hubo un error ({e}).")
            print("Usando conexión local como respaldo...")

    generate_qr(url, is_public)

@app.on_event("startup")
async def startup_event():
    # Lo corremos en un hilo para no bloquear el inicio de FastAPI
    threading.Thread(target=setup_tunnel_and_qr, daemon=True).start()
    print("Servidor inicializado.")

@app.get("/", response_class=FileResponse)
async def read_root():
    return "index.html"

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

