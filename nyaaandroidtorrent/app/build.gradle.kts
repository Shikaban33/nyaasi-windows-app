plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

// APK files are named NyaaTorrent-<cpu>-release.apk
base.archivesName = "NyaaTorrent"

android {
    namespace = "com.nyaatorrent"
    // Android 17 QPR2 (API 37.2): Compose 1.13 and Coil 3.7 need at least 37.1
    compileSdk {
        version = release(37) {
            minorApiLevel = 2
        }
    }

    defaultConfig {
        applicationId = "com.nyaatorrent"
        minSdk = 26 // Android 8.0: phones from ~2017 on and nearly every Android TV
        targetSdk = 37
        versionCode = 1
        versionName = "0.1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // Installed by hand as an APK: sign release builds with the debug key
            // so `assembleRelease` gives an installable file without extra setup
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    // One APK per CPU type keeps each one small (libtorrent, libVLC and the
    // torrent-engine's libgojni.so are native code), plus a universal APK that runs everywhere
    splits {
        abi {
            isEnable = true
            reset()
            include("arm64-v8a", "armeabi-v7a", "x86_64", "x86")
            isUniversalApk = true
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        compose = true
    }
    lint {
        // Media3's @UnstableApi is opted into project-wide above
        disable += "UnsafeOptInUsageError"
    }
    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
    }
}

// Built-in Kotlin (AGP 9): jvmTarget follows compileOptions above
kotlin {
    compilerOptions {
        // (Media3's @UnstableApi is an Android lint check, handled in `lint` above)
        optIn.addAll(
            "androidx.compose.material3.ExperimentalMaterial3Api",
            "androidx.compose.foundation.layout.ExperimentalLayoutApi",
        )
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)

    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.graphics)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    debugImplementation(libs.compose.ui.tooling)

    implementation(libs.media3.exoplayer)
    implementation(libs.media3.ui)
    // VLC: plays what Android's decoders can't (10-bit H.264, TrueHD/DTS, styled ASS subtitles)
    implementation(libs.libvlc)

    // Downloads (and watching one while it downloads)
    implementation(libs.libtorrent4j)
    implementation(libs.libtorrent4j.arm64)
    implementation(libs.libtorrent4j.arm)
    implementation(libs.libtorrent4j.x86)
    implementation(libs.libtorrent4j.x64)
    // Streams: the shared torrent-engine library (anacrolix/torrent, Go via gomobile; minSdk 26).
    // Brings its own R8 keep rules (go.**, its gobind classes) and the INTERNET permission.
    // Only one gomobile library may be in the app (go.Seq, libgojni.so)
    implementation(libs.torrent.engine)

    implementation(libs.okhttp)
    implementation(libs.coil.compose)
    implementation(libs.coil.network)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.android)

    // JVM unit tests only (no device, no native libraries): see TESTING.md
    testImplementation(libs.junit)
}
