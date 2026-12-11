# Runbook para Antigravity (Perfil Propio en Mac): Entorno + Mewtwo iOS

Ejecuta estos pasos en el **perfil propio de macOS** del usuario (sin tocar el perfil de su hermano).

> **Notas:**
> - Si `/Applications/Xcode.app` ya existe en la Mac, ya está disponible para este perfil.
> - No se requiere `ObsidianVault` en la Mac para compilar la app (el backend y el Vault corren en la PC Linux en `https://dell.tail30b08d.ts.net`).

---

## 1. Verificar e instalar Homebrew, Python, Node.js y CocoaPods

1. **Homebrew** (si `which brew` falla):
   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
   eval "$(/opt/homebrew/bin/brew shellenv)"
   ```

2. **Python, Node.js y CocoaPods**:
   ```bash
   brew install python node cocoapods
   ```

3. **Xcode CLI y licencia**:
   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   sudo xcodebuild -license accept
   ```

---

## 2. Clonar el proyecto y preparar Capacitor iOS

```bash
git clone https://github.com/YecksonG/Control-Remoto-Agy.git
cd Control-Remoto-Agy
npm init -y
npm install @capacitor/core @capacitor/cli @capacitor/ios
npx cap add ios
npx cap sync ios
```

### Configurar icono de Mewtwo en iOS
```bash
sips -z 1024 1024 static/mewtwo-icon.jpg --out ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png
```
*(Verificar que `Contents.json` de `AppIcon.appiconset` apunte a `AppIcon-512@2x.png`).*

---

## 3. Compilar e instalar en iPhone

### Opción A: Directo con Xcode
```bash
npx cap open ios
```
- En Xcode: **Signing & Capabilities** → seleccionar el **Apple ID** del usuario en *Team*.
- Conectar el iPhone desbloqueado (con *Developer Mode* activo) y presionar **Run (`⌘R`)**.

### Opción B: Exportar `Mewtwo.ipa` para SideStore (renovación automática sin cable)
```bash
cd ios/App
xcodebuild -project App.xcodeproj -scheme App -configuration Debug -sdk iphoneos -derivedDataPath build
mkdir -p Payload && cp -r build/Build/Products/Debug-iphoneos/App.app Payload/
zip -r Mewtwo.ipa Payload
```
Pasar `Mewtwo.ipa` al iPhone e importarlo en **SideStore** (`https://sidestore.io`).
