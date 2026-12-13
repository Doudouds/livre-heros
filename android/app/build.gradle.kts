plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "fr.portesimaginaire.remote"
    compileSdk = 36
    defaultConfig {
        applicationId = "fr.portesimaginaire.remote"
        minSdk = 26
        targetSdk = 36
        versionCode = 6
        versionName = "1.3.2"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }
    flavorDimensions += "edition"
    productFlavors {
        create("distribution") { dimension = "edition" }
        create("personal") {
            dimension = "edition"
            applicationIdSuffix = ".admin"
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    "personalImplementation"("com.github.mwiede:jsch:2.28.9")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
