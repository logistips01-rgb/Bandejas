// Configuración del proyecto Firebase (cliente web).
// Estos valores NO son secretos: la seguridad se controla con Firebase Auth
// y las reglas de seguridad de Firestore (ver firestore.rules).
//
// Copia aquí la config de tu proyecto: Consola Firebase -> Configuración del
// proyecto -> Tus apps -> SDK de configuración.

export const firebaseConfig = {
  apiKey: "TU_API_KEY",
  authDomain: "TU_PROYECTO.firebaseapp.com",
  projectId: "TU_PROYECTO",
  storageBucket: "TU_PROYECTO.appspot.com",
  messagingSenderId: "TU_SENDER_ID",
  appId: "TU_APP_ID",
};

// Nombre de la colección de Firestore (debe coincidir con watcher/config.json)
export const COLECCION = "dashboard_aprov";
