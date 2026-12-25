plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

// APK files are named NyaaTorrent-<cpu>-release.apk
base.archivesName = "NyaaTorrent"

// Version from git tags vX.Y.Z, the same as the Windows exe: the versioning package of
// project-packages (gradle/versioning.gradle.kts is its Gradle file, copied from the
// versioning-v0.1.1 release). "2.2.0" at a tag, "2.2.0-dev.5" after it, "0.0.0" without;
// versionCode grows with each (2.2.0 -> 2020000).
apply(from = rootProject.file("gradle/versioning.gradle.kts"))
val tagVersionName = extra["tagVersionName"] as String
val tagVersionCode = extra["tagVersionCode"] as Int

// Release signing key, kept outside the repo: in ~/.gradle/gradle.properties
//   nyaatorrent.release.storeFile=C:/Users/<you>/.android/nyaatorrent-release.p12
//   nyaatorrent.release.storePassword=...   nyaatorrent.release.keyAlias=nyaatorrent
//   nyaatorrent.release.keyPassword=...
// Without it release APKs come out unsigned (...-release-unsigned.apk), never
// signed with the debug key.
val releaseKey = listOf("storeFile", "storePassword", "keyAlias", "keyPassword")
    .associateWith { providers.gradleProperty("nyaatorrent.release.$it").orNull }
val hasReleaseKey = releaseKey.values.all { !it.isNullOrBlank() }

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
        versionCode = tagVersionCode
        versionName = tagVersionName
    }

    signingConfigs {
        if (hasReleaseKey) {
            create("release") {
                storeFile = file(releaseKey.getValue("storeFile")!!)
                storePassword = releaseKey.getValue("storePassword")
                keyAlias = releaseKey.getValue("keyAlias")
                keyPassword = releaseKey.getValue("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // The release key (see releaseKey above); unsigned without it
            signingConfig = if (hasReleaseKey) signingConfigs.getByName("release") else null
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
        // Media3's @UnstableApi (a lint check, not a Kotlin opt-in): allowed project-wide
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
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    // Debug builds only: Android Studio's Layout Inspector (the app has no @Preview, so no ui-tooling-preview)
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
    // Release names: quality chips, safety warnings, batch episode files, "can this device decode it"
    // (plain Kotlin/JVM from the same GitHub Packages repository; the app's glue is torrent/ReleaseChecks.kt)
    implementation(libs.release.picker)

    implementation(libs.okhttp)
    implementation(libs.coil.compose)
    implementation(libs.coil.network)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.android)

    // JVM unit tests only (no device, no native libraries)
    testImplementation(libs.junit)
}
