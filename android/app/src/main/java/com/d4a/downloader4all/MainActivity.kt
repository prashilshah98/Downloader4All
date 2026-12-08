package com.d4a.downloader4all

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import com.d4a.downloader4all.ui.App
import com.d4a.downloader4all.ui.D4ATheme

class MainActivity : ComponentActivity() {
    /** Shown when Start is pressed without storage access. */
    private var askStorage by mutableStateOf(false)

    private val legacyStorage = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) startDownloads()
    }
    private val notifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        handleShare(intent)
        setContent {
            D4ATheme {
                App(
                    onStart = ::onStartPressed,
                    onCancel = { DownloadService.cancel(this) },
                    askStorage = askStorage,
                    onStorageDialogResult = { open ->
                        askStorage = false
                        if (open) openAllFilesAccess()
                    },
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleShare(intent)
    }

    override fun onResume() {
        super.onResume()
        // Coming back from the "All files access" screen with access granted: go on.
        if (pendingStart && hasStorageAccess()) {
            pendingStart = false
            startDownloads()
        }
    }

    private var pendingStart = false

    /** "Share -> Downloader4All": add every link in the shared text to the links box. */
    private fun handleShare(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND) return
        val text = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return
        val links = LINK_RE.findAll(text).map { it.value.trimEnd('.', ',', ')', '"', '\'') }.toList()
        if (links.isEmpty()) return
        DownloadState.draft.value = (DownloadState.draft.value.trimEnd().lines() + links)
            .filter { it.isNotBlank() }.distinct().joinToString("\n")
        intent.action = null // don't add it again on rotation
    }

    private fun onStartPressed() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        when {
            hasStorageAccess() -> startDownloads()
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.R -> askStorage = true
            else -> legacyStorage.launch(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        }
    }

    private fun hasStorageAccess(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED
        }

    private fun openAllFilesAccess() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
        pendingStart = true
        val appScreen = Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:$packageName"))
        try {
            startActivity(appScreen)
        } catch (_: Exception) {
            startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
        }
    }

    private fun startDownloads() {
        val text = DownloadState.draft.value
        if (text.isBlank()) return
        DownloadService.start(this, text)
    }

    companion object {
        private val LINK_RE = Regex("""https?://\S+""")
    }
}
