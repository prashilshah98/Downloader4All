import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

// Release signing: android/keystore.properties (git-ignored) with storeFile, storePassword,
// keyAlias, keyPassword. Without it, only the debug APK is signed.
val keystoreProps = Properties().apply {
    val file = rootProject.file("keystore.properties")
    if (file.isFile) file.inputStream().use { load(it) }
}

android {
    namespace = "com.d4a.downloader4all"
    compileSdk {
        version = release(37) { minorApiLevel = 1 }   // current Compose needs 37.1
    }

    defaultConfig {
        applicationId = "com.d4a.downloader4all"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    signingConfigs {
        if (keystoreProps.getProperty("storeFile") != null) {
            create("release") {
                storeFile = rootProject.file(keystoreProps.getProperty("storeFile"))
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
    }
}

// The Python core lives once, in ../../core/downloader4all. Copy it into the build before
// every build so the APK always carries the same code as the PC command line.
val corePython = layout.buildDirectory.dir("generated/d4a-python")
val copyCorePython = tasks.register<Sync>("copyCorePython") {
    from(rootProject.file("../core/downloader4all")) {
        exclude("**/__pycache__/**", "**/*.pyc")
        exclude("gui.py") // the PC window (tkinter); the phone has its own screens
    }
    into(corePython.map { it.dir("downloader4all") })
}
tasks.named("preBuild") { dependsOn(copyCorePython) }
tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }
    .configureEach { dependsOn(copyCorePython) }

// Chaquopy needs a Python 3.13 on the build PC to install the packages below. It looks for
// one on PATH; otherwise set buildPython=<path to python.exe> in android/local.properties.
val localProps = Properties().apply {
    val file = rootProject.file("local.properties")
    if (file.isFile) file.inputStream().use { load(it) }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        localProps.getProperty("buildPython")?.let { buildPython(it) }
        pip {
            install("requests")
            install("beautifulsoup4")
            install("pycryptodome")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir("build/generated/d4a-python")
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.11.01")
    implementation(composeBom)
    implementation("androidx.core:core-ktx:1.19.1")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.1")
    implementation("androidx.datastore:datastore-preferences:1.3.0")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
}
