pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        // The streaming engine (io.github.shikaban33:torrent-engine) on GitHub Packages.
        // Even downloads need a token with read:packages: gpr.user / gpr.key in
        // ~/.gradle/gradle.properties (never in this project), or GITHUB_ACTOR / GITHUB_TOKEN
        maven {
            name = "GitHubPackages"
            url = uri("https://maven.pkg.github.com/Shikaban33/project-packages")
            credentials {
                username = providers.gradleProperty("gpr.user").orElse(providers.environmentVariable("GITHUB_ACTOR")).orNull
                password = providers.gradleProperty("gpr.key").orElse(providers.environmentVariable("GITHUB_TOKEN")).orNull
            }
            // Only this library comes from here: other lookups never hit GitHub
            content { includeGroup("io.github.shikaban33") }
        }
    }
}

rootProject.name = "NyaaTorrent"
include(":app")
