package com.d4a.downloader4all

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.chaquo.python.Python
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.FlowPreview
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.sample
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONObject

/**
 * Runs downloads in the background (screen off, app closed) as a foreground service.
 * One run at a time; links started while a run is going are queued.
 */
class DownloadService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var worker: Thread? = null
    private var notifier: Job? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val text = intent.getStringExtra(EXTRA_LINKS).orEmpty()
                goForeground()
                if (worker?.isAlive == true) DownloadState.enqueue(text) else startRun(text)
            }
            ACTION_CANCEL -> cancelAll()
        }
        return START_NOT_STICKY
    }

    /** Android 15+: the daily dataSync time is used up. Partial files are kept. */
    override fun onTimeout(startId: Int, fgsType: Int) {
        cancelAll()
        stopSelf()
    }

    override fun onDestroy() {
        cancelAll()
        releaseLocks()
        scope.cancel()
        super.onDestroy()
    }

    private fun cancelAll() {
        DownloadState.clearQueue()
        if (worker?.isAlive == true) {
            Thread { runCatching { bridge().callAttr("cancel") } }.start()
        }
    }

    private fun bridge() = Python.getInstance().getModule("d4a_bridge")

    private fun goForeground() {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC else 0
        ServiceCompat.startForeground(this, NOTIFY_PROGRESS, progressNotification(DownloadState.state.value), type)
    }

    private fun startRun(text: String) {
        acquireLocks()
        DownloadState.beginRun()
        startNotifier()
        worker = Thread({
            val options = runBlocking { SettingsStore.load(applicationContext) }.toOptionsJson()
            val summary = try {
                val result = JSONObject(bridge().callAttr("start", text, options, DownloadState).toString())
                describe(result)
            } catch (e: Exception) {
                "Stopped: ${e.message ?: e.javaClass.simpleName}"
            }
            scope.launch { onRunFinished(summary) }
        }, "d4a-run").apply { start() }
    }

    private fun onRunFinished(summary: String) {
        DownloadState.endRun(summary)
        val next = DownloadState.takeQueued()
        if (next != null) {
            startRun(next)
            return
        }
        notifier?.cancel()
        releaseLocks()
        notifyResult(summary)
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun describe(result: JSONObject): String {
        if (result.optString("message") == "no links") return "No links to download."
        val failed = result.optJSONArray("failed")?.length() ?: 0
        val parts = mutableListOf("${result.optInt("downloaded")} downloaded", "${result.optInt("skipped")} skipped")
        if (failed > 0) parts += "$failed failed"
        if (result.optBoolean("cancelled")) parts += "cancelled"
        return parts.joinToString(", ")
    }

    @OptIn(FlowPreview::class)
    private fun startNotifier() {
        notifier?.cancel()
        notifier = scope.launch {
            DownloadState.state.sample(1000).collect { state ->
                if (state.running) {
                    getSystemService(NotificationManager::class.java)
                        .notify(NOTIFY_PROGRESS, progressNotification(state))
                }
            }
        }
    }

    private fun openAppIntent(): PendingIntent = PendingIntent.getActivity(
        this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    private fun progressNotification(state: RunState): Notification {
        val cancel = PendingIntent.getService(
            this, 1, Intent(this, DownloadService::class.java).setAction(ACTION_CANCEL),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val total = state.totalFiles
        val text = if (total > 0) {
            "${state.finishedFiles} of $total files · ${formatBytes(state.speed.toLong())}/s"
        } else {
            "Reading links…"
        }
        return NotificationCompat.Builder(this, D4AApplication.CHANNEL_PROGRESS)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Downloading")
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(openAppIntent())
            .setProgress(total.coerceAtLeast(1), state.finishedFiles, total == 0)
            .addAction(0, "Cancel", cancel)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    private fun notifyResult(summary: String) {
        val notification = NotificationCompat.Builder(this, D4AApplication.CHANNEL_RESULT)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Downloads finished")
            .setContentText(summary)
            .setAutoCancel(true)
            .setContentIntent(openAppIntent())
            .build()
        runCatching { getSystemService(NotificationManager::class.java).notify(NOTIFY_RESULT, notification) }
    }

    @SuppressLint("WakelockTimeout")
    private fun acquireLocks() {
        if (wakeLock == null) {
            wakeLock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Downloader4All:run").apply { acquire() }
        }
        if (wifiLock == null) {
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            } else {
                @Suppress("DEPRECATION") WifiManager.WIFI_MODE_FULL_HIGH_PERF
            }
            wifiLock = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
                .createWifiLock(mode, "Downloader4All:run").apply { acquire() }
        }
    }

    private fun releaseLocks() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        wifiLock?.let { if (it.isHeld) it.release() }
        wifiLock = null
    }

    companion object {
        const val ACTION_START = "com.d4a.downloader4all.START"
        const val ACTION_CANCEL = "com.d4a.downloader4all.CANCEL"
        const val EXTRA_LINKS = "links"
        private const val NOTIFY_PROGRESS = 1
        private const val NOTIFY_RESULT = 2

        fun start(context: Context, links: String) {
            val intent = Intent(context, DownloadService::class.java)
                .setAction(ACTION_START).putExtra(EXTRA_LINKS, links)
            ContextCompat.startForegroundService(context, intent)
        }

        fun cancel(context: Context) {
            context.startService(Intent(context, DownloadService::class.java).setAction(ACTION_CANCEL))
        }
    }
}

fun formatBytes(bytes: Long): String {
    var value = bytes.toDouble()
    for (unit in listOf("B", "KB", "MB", "GB")) {
        if (value < 1024 || unit == "GB") {
            return if (unit == "B") "${value.toLong()} $unit" else String.format("%.1f %s", value, unit)
        }
        value /= 1024
    }
    return "$bytes B"
}
