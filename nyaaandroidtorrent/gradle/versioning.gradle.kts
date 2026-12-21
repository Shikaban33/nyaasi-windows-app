// versioning for Gradle: the version of the checked-out commit from git tags
// <prefix>X.Y.Z, the same rules as the versioning Python package:
//   "2.1.0" on the tagged commit, "2.1.0-dev.5" five commits after it,
//   the fallback ("0.0.0") without a tag;
//   versionCode = major*1_000_000 + minor*10_000 + patch*100 + dev count (max 99):
//   2.1.0 -> 2010000, 2.1.0-dev.5 -> 2010005, 2.1.1 -> 2010100.
//
// Use, in a module's build.gradle.kts (copy this file into the project, e.g.
// gradle/versioning.gradle.kts):
//   apply(from = rootProject.file("gradle/versioning.gradle.kts"))
//   val tagVersionName: String by extra
//   val tagVersionCode: Int by extra
//   android { defaultConfig { versionName = tagVersionName; versionCode = tagVersionCode } }
//
// Gradle properties (gradle.properties or -P):
//   versioning.prefix=v          the tag prefix (e.g. app-v)
//   versioning.fallback=0.0.0    the version without a tag
//   versioning.version=1.2.3     use this instead of the tags (e.g. in CI)

val versioningPrefix = providers.gradleProperty("versioning.prefix").getOrElse("v")
val versioningFallback = providers.gradleProperty("versioning.fallback").getOrElse("0.0.0")

val versioningName: String = providers.gradleProperty("versioning.version").orNull ?: run {
    val described = providers.exec {
        commandLine("git", "describe", "--tags", "--long", "--match", "$versioningPrefix[0-9]*")
        isIgnoreExitValue = true
    }.standardOutput.asText.map { it.trim() }.getOrElse("")
    Regex("^" + Regex.escape(versioningPrefix) + """(\d+\.\d+\.\d+)-(\d+)-g[0-9a-f]+$""")
        .matchEntire(described)
        ?.destructured
        ?.let { (base, ahead) -> if (ahead == "0") base else "$base-dev.$ahead" }
        ?: versioningFallback
}

val versioningCode: Int = run {
    val m = Regex("""^(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?$""").matchEntire(versioningName)
        ?: return@run 1
    val (major, minor, patch) = m.groupValues.subList(1, 4).map { it.toInt() }
    require(minor < 100 && patch < 100) { "versioning: minor and patch must be below 100 ($versioningName)" }
    val dev = m.groupValues[4].toIntOrNull() ?: 0
    maxOf(1, major * 1_000_000 + minor * 10_000 + patch * 100 + minOf(dev, 99))
}

extra["tagVersionName"] = versioningName
extra["tagVersionCode"] = versioningCode
