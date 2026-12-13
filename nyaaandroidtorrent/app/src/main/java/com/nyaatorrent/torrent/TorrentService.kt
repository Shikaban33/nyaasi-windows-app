package com.nyaatorrent.torrent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.nyaatorrent.MainActivity
import com.nyaatorrent.NyaaApp
import com.nyaatorrent.data.formatBytes
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** Keeps downloads going while the app is in the background, with a progress notification. */
class TorrentService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var job: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        createChannel()
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        } else 0
        ServiceCompat.startForeground(this, NOTIFICATION_ID, notification("Starting downloads…", null), type)
        // A start can reach this instance after watch() ended (stopSelf is undone by
        // the new start): a finished job must not leave the service without a watcher
        if (job?.isActive != true) job = scope.launch { watch() }
        return START_NOT_STICKY
    }

    private suspend fun watch() {
        val downloads = (application as NyaaApp).container.downloads
        delay(3000) // give new downloads a moment to appear
        while (true) {
            val items = downloads.items.value
            if (!downloads.hasActive) break
            val total = items.sumOf { it.totalBytes }
            val done = items.sumOf { it.doneBytes }
            val speed = items.sumOf { it.speedBytes }
            val title = if (items.size == 1) items[0].name else "${items.size} downloads"
            val percent = if (total > 0) (done * 100 / total).toInt() else null
            val text = buildString {
                if (percent != null) append("$percent% · ")
                append("${formatBytes(speed)}/s")
            }
            getSystemService(NotificationManager::class.java)
                .notify(NOTIFICATION_ID, notification(title, text, percent))
            delay(2000)
        }
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun notification(title: String, text: String?, percent: Int? = null): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle(title)
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setContentIntent(open)
            .apply { if (percent != null) setProgress(100, percent, false) }
            .build()
    }

    private fun createChannel() {
        val channel = NotificationChannel(CHANNEL_ID, "Downloads", NotificationManager.IMPORTANCE_LOW)
        getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
    }

    // Android 15 limits background data sync to 6 hours a day
    override fun onTimeout(startId: Int, fgsType: Int) {
        stopSelf()
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL_ID = "downloads"
        private const val NOTIFICATION_ID = 1

        fun start(context: Context) {
            runCatching {
                ContextCompat.startForegroundService(context, Intent(context, TorrentService::class.java))
            }
        }
    }
}
