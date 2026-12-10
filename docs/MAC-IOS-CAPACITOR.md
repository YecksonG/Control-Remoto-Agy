# Runbook para Antigravity en Mac: Compilar Mewtwo como App Nativa iOS (Capacitor)

> **Nota sobre Tailscale:** Para compilar la app en la Mac **no hace falta Tailscale** en la Mac (solo necesitas Tailscale activo en el **iPhone** y en tu **PC Linux**). Instalar Tailscale en la Mac es opcional si quieres acceder por SSH a tu PC Linux.

Entrégale este archivo al **Antigravity de tu Mac** dentro de la carpeta del repositorio `Control-Remoto-Agy` para que prepare el entorno y compile la app hacia tu iPhone.

---

## 1. Verificar e instalar dependencias en la Mac (si no existen)

1. **Homebrew** (si `which brew` falla):
   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```

2. **Xcode** (obligatorio para compilar iOS):
   - Verificar si existe: `xcode-select -p` o `/Applications/Xcode.app`.
   - Si no existe, instalar desde la **Mac App Store** (o con `mas install 497799835` si `mas` está instalado: `brew install mas && mas install 497799835`).
   - Luego ejecutar:
     ```bash
     sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
     sudo xcodebuild -license accept
     ```

3. **Node.js** (si `which node` falla):
   ```bash
   brew install node
   ```

4. **CocoaPods** (si `which pod` falla):
   ```bash
   brew install cocoapods
   ```

---

## 2. Configurar Capacitor e iOS en el proyecto

Ejecutar en la raíz de `Control-Remoto-Agy` (ya incluye `capacitor.config.json` apuntando a `https://dell.tail30b08d.ts.net`):

```bash
npm init -y
npm install @capacitor/core @capacitor/cli @capacitor/ios
npx cap add ios
npx cap sync ios
```

---

## 3. Configurar el icono de Mewtwo en iOS

- Redimensionar `static/mewtwo-icon.jpg` a `1024x1024` (por ejemplo con `sips -z 1024 1024 static/mewtwo-icon.jpg --out ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png`) y asegurarse de que `Contents.json` de `AppIcon.appiconset` apunte a ese archivo.

---

## 4. Abrir Xcode y desplegar en el iPhone (sin App Store)

```bash
npx cap open ios
```

1. Conecta el **iPhone por cable USB** a la Mac y confía en la computadora si el iPhone lo pide.
2. En Xcode: selecciona el target **App** → **Signing & Capabilities** → selecciona tu **Apple ID** en *Team* (funciona con Apple ID gratuita para uso personal).
3. Elige tu iPhone como destino arriba y presiona **Run (`⌘R`)**.
4. En el iPhone (solo la primera vez): ve a **Ajustes → General → VPN y gestión de dispositivos** y confía en tu certificado de desarrollador.

> Como `capacitor.config.json` carga `https://dell.tail30b08d.ts.net`, cada cambio que hagas en el servidor Linux se reflejará en vivo en la app del iPhone sin tener que recompilar en Xcode.
