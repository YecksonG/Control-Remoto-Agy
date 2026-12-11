# Guía Completa: Configurar tu Perfil Propio en Mac para Mewtwo iOS

Esta guía deja todo listo en **tu propio usuario de macOS** (sin tocar el perfil de tu hermano).

> **Nota sobre Xcode:** Si Xcode ya está instalado en `/Applications/Xcode.app`, ya está disponible para todos los usuarios de la Mac; no hace falta descargarlo de nuevo.

---

## 1. Abrir Terminal en tu perfil de Mac y preparar Homebrew

1. Verifica si `brew` ya responde:
   ```bash
   which brew || /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```
2. Si acabas de instalar Homebrew, agrega `brew` a tu `~/.zprofile` (Apple Silicon):
   ```bash
   echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
   eval "$(/opt/homebrew/bin/brew shellenv)"
   ```

---

## 2. Instalar Python, Node.js y CocoaPods

```bash
brew install python node cocoapods
```

Verifica Xcode en tu perfil:
```bash
sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
sudo xcodebuild -license accept
```
*(Si `xcode-select` dice que no existe `/Applications/Xcode.app`, instálalo desde la Mac App Store con tu Apple ID).*

---

## 3. Instalar Antigravity (`agy`) e iniciar sesión

1. Instala Antigravity según tu método habitual en macOS (o copia/instala la app/CLI en tu perfil).
2. Inicia sesión en tu terminal con:
   ```bash
   agy auth login
   ```
   *(O abre Antigravity en tu perfil e inicia sesión con tu cuenta).*

---

## 4. Clonar el proyecto y compilar Mewtwo para iOS

```bash
git clone https://github.com/YecksonG/Control-Remoto-Agy.git
cd Control-Remoto-Agy
npm init -y
npm install @capacitor/core @capacitor/cli @capacitor/ios
npx cap add ios
npx cap sync ios
```

### Poner el icono de Mewtwo en iOS
```bash
sips -z 1024 1024 static/mewtwo-icon.jpg --out ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png
```
*(Asegúrate en Xcode o en `Contents.json` que `AppIcon` apunte a `AppIcon-512@2x.png`).*

---

## 5. Instalar en tu iPhone (Xcode o SideStore)

### Opción A: Directo con Xcode
```bash
npx cap open ios
```
- En Xcode: **Signing & Capabilities** → selecciona tu **Apple ID** en *Team* (ahora usará tu propio llavero de tu perfil de Mac, sin pedir la clave de tu hermano).
- Conecta el iPhone desbloqueado (con *Developer Mode* activo) y presiona **Run (`⌘R`)**.

### Opción B: Exportar `.ipa` para SideStore (para no depender del cable cada 7 días)
```bash
cd ios/App
xcodebuild -project App.xcodeproj -scheme App -configuration Debug -sdk iphoneos -derivedDataPath build
mkdir -p Payload && cp -r build/Build/Products/Debug-iphoneos/App.app Payload/
zip -r Mewtwo.ipa Payload
```
Pasa `Mewtwo.ipa` al iPhone e impórtalo en **SideStore** (`https://sidestore.io`).
