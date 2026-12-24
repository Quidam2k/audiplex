import groovy.json.JsonSlurper

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.ksp)
    alias(libs.plugins.hilt)
}

android {
    namespace = "com.audiplex.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.audiplex.app"
        minSdk = 26
        targetSdk = 34
        // #8580: the name is the build date (Pacific), .N for another build that day; the code just climbs.
        // Raise both with Pantheon's scripts/bump_android_version.py before each build.
        // MERGING a branch that still has version.properties: keep the HIGHER code, drop the counter file.
        versionCode = 125  // #2192 internal counter, bumped from 124 #8132
        versionName = "26.12.24"  // #2192 Todd-facing build date, bumped from 26.12.23.2 #8132
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    testOptions { unitTests.isIncludeAndroidResources = true }  // #8513 the tab row picture test
}

// #8580: a phone is only offered a HIGHER versionCode, so a forgotten bump would leave it on the old build.
// Packages only (assemble/install), never compiles or tests.
gradle.taskGraph.whenReady {
    if (allTasks.none { it.project == project && it.name in setOf("packageDebug", "packageRelease") }) return@whenReady
    val code = android.defaultConfig.versionCode!!
    val served = (findProperty("audiplex.servedApkDir") as String?) ?: System.getenv("AUDIPLEX_SERVED_APK_DIR")
        ?: throw GradleException("Which folder does the server hand out? Add -Paudiplex.servedApkDir=<folder with its output-metadata.json>, or =none if no server offers this app.")
    val folders = listOf("debug", "release").map { layout.buildDirectory.dir("outputs/apk/$it").get().asFile } +
        listOfNotNull(served.takeIf { it != "none" }?.let { file(it) })
    if (served != "none" && !File(folders.last(), "output-metadata.json").exists())
        throw GradleException("No output-metadata.json in the served folder $served")
    for (folder in folders) {
        val meta = File(folder, "output-metadata.json").takeIf { it.exists() } ?: continue
        val there = ((JsonSlurper().parse(meta) as Map<*, *>)["elements"] as List<*>).maxOf { ((it as Map<*, *>)["versionCode"] as Number).toInt() }
        if (there >= code) throw GradleException(
            "Bump first: this build is code $code and $folder already holds code $there. In the Pantheon folder run: " +
                "python scripts/bump_android_version.py phone --root \"${rootDir.parentFile}\" (commit build.gradle.kts before and after)")
    }
}

dependencies {
    // Compose BOM
    val composeBom = platform(libs.compose.bom)
    implementation(composeBom)
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.graphics)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    debugImplementation(libs.compose.ui.tooling)

    // AndroidX
    implementation(libs.core.ktx)
    implementation(libs.activity.compose)
    implementation(libs.navigation.compose)
    implementation(libs.lifecycle.viewmodel.compose)
    implementation(libs.lifecycle.runtime.compose)
    implementation(libs.datastore.preferences)
    implementation(libs.room.runtime)
    implementation(libs.room.ktx)
    ksp(libs.room.compiler)
    implementation(libs.work.runtime.ktx)

    // Hilt
    implementation(libs.hilt.android)
    ksp(libs.hilt.compiler)
    implementation(libs.hilt.navigation.compose)
    implementation(libs.hilt.work)
    ksp(libs.hilt.work.compiler)

    // Media3
    implementation(libs.media3.exoplayer)
    implementation(libs.media3.datasource.okhttp)
    implementation(libs.media3.session)
    implementation(libs.media3.ui)

    // Networking
    implementation(libs.retrofit)
    implementation(libs.retrofit.moshi)
    implementation(libs.moshi)
    ksp(libs.moshi.codegen)
    implementation(libs.okhttp)
    implementation(libs.okhttp.logging)

    // Image loading
    implementation(libs.coil.compose)
    implementation(libs.coil.network)

    // Testing (JVM unit tests — ./gradlew test)
    testImplementation(libs.junit)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.robolectric)  // #7759 a real NavController on the JVM
    testImplementation(composeBom)  // #8575
    testImplementation(libs.compose.ui.test.junit4)  // #8575 layout tests; never in the app itself
}
