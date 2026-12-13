package com.nyaatorrent.data

import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

/** One shared HTTP client (connection pool, cache of DNS lookups). */
object Http {
    const val USER_AGENT = "NyaaTorrent-Android"

    val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().header("User-Agent", USER_AGENT).build())
        }
        .build()
}
