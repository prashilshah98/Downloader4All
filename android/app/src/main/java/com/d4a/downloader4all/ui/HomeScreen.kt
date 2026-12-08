package com.d4a.downloader4all.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.d4a.downloader4all.DownloadState
import com.d4a.downloader4all.FileRow
import com.d4a.downloader4all.FileStatus
import com.d4a.downloader4all.LinkRow
import com.d4a.downloader4all.formatBytes

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun App(
    onStart: () -> Unit,
    onCancel: () -> Unit,
    askStorage: Boolean,
    onStorageDialogResult: (open: Boolean) -> Unit,
) {
    var showSettings by rememberSaveable { mutableStateOf(false) }
    BackHandler(enabled = showSettings) { showSettings = false }
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(if (showSettings) "Settings" else "Downloader4All") },
                actions = {
                    TextButton(onClick = { showSettings = !showSettings }) {
                        Text(if (showSettings) "Done" else "Settings")
                    }
                },
            )
        },
    ) { padding ->
        if (showSettings) {
            SettingsScreen(Modifier.padding(padding))
        } else {
            HomeScreen(onStart, onCancel, Modifier.padding(padding))
        }
    }
    if (askStorage) {
        AlertDialog(
            onDismissRequest = { onStorageDialogResult(false) },
            title = { Text("Allow file access") },
            text = {
                Text(
                    "Downloader4All saves into Download/Downloader4All and needs \"All files access\" " +
                        "to write there and to resume or skip files it already has. " +
                        "Turn it on in the next screen, then come back.",
                )
            },
            confirmButton = { TextButton(onClick = { onStorageDialogResult(true) }) { Text("Open settings") } },
            dismissButton = { TextButton(onClick = { onStorageDialogResult(false) }) { Text("Not now") } },
        )
    }
}

/** One entry of the list: a link header or one of its files. */
private sealed interface ListItem {
    val key: String
    data class Header(val link: LinkRow, override val key: String) : ListItem
    data class File(val file: FileRow, override val key: String) : ListItem
}

@Composable
private fun HomeScreen(onStart: () -> Unit, onCancel: () -> Unit, modifier: Modifier) {
    val context = LocalContext.current
    val state by DownloadState.state.collectAsStateWithLifecycle()
    val draft by DownloadState.draft.collectAsStateWithLifecycle()
    val rows = state.links.flatMapIndexed { i, link ->
        listOf<ListItem>(ListItem.Header(link, "h$i")) + link.files.mapIndexed { j, file -> ListItem.File(file, "f$i/$j") }
    }

    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        item {
            OutlinedTextField(
                value = draft,
                onValueChange = { DownloadState.draft.value = it },
                modifier = Modifier.fillMaxWidth(),
                minLines = 4,
                maxLines = 10,
                label = { Text("Links") },
                placeholder = { Text("One link per line; add a password after a space") },
            )
        }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { paste(context) }) { Text("Paste") }
                OutlinedButton(onClick = { DownloadState.draft.value = "" }, enabled = draft.isNotEmpty()) { Text("Clear") }
                Spacer(Modifier.weight(1f))
                if (state.running) {
                    OutlinedButton(onClick = onStart, enabled = draft.isNotBlank()) { Text("Queue") }
                    Button(onClick = onCancel) { Text("Cancel") }
                } else {
                    Button(onClick = onStart, enabled = draft.isNotBlank()) { Text("Start") }
                }
            }
        }
        if (state.running || state.links.isNotEmpty()) {
            item {
                val status = when {
                    state.running && state.totalFiles > 0 ->
                        "${state.finishedFiles} of ${state.totalFiles} files · ${formatBytes(state.speed.toLong())}/s"
                    state.running -> "Reading links…"
                    else -> state.summary.orEmpty()
                }
                Text(status, style = MaterialTheme.typography.titleSmall)
                if (state.queued.isNotEmpty()) {
                    Text("${state.queued.size} more batch(es) queued", style = MaterialTheme.typography.bodySmall)
                }
            }
        } else if (state.summary != null) {
            item { Text(state.summary.orEmpty(), style = MaterialTheme.typography.titleSmall) }
        }
        items(rows, key = { it.key }) { row ->
            when (row) {
                is ListItem.Header -> LinkHeader(row.link)
                is ListItem.File -> FileLine(row.file)
            }
        }
    }
}

@Composable
private fun LinkHeader(link: LinkRow) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp)) {
            Text(link.url, maxLines = 1, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.SemiBold)
            when {
                link.error != null -> Text(link.error, color = MaterialTheme.colorScheme.error)
                link.count == null -> Text("Reading…", style = MaterialTheme.typography.bodySmall)
                else -> Text(
                    "${link.count} file(s) → ${link.folder}",
                    style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
            }
            link.warnings.forEach {
                Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
            }
        }
    }
}

@Composable
private fun FileLine(file: FileRow) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 8.dp)) {
        Text(file.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
        val total = file.total
        when (file.status) {
            FileStatus.Downloading, FileStatus.Retrying -> {
                if (total != null && total > 0) {
                    LinearProgressIndicator(
                        progress = { (file.done.toFloat() / total).coerceIn(0f, 1f) },
                        modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp),
                    )
                } else {
                    LinearProgressIndicator(Modifier.fillMaxWidth().padding(vertical = 2.dp))
                }
                val sizeText = if (total != null && total > 0) {
                    "${formatBytes(file.done)} of ${formatBytes(total)} · ${(file.done * 100 / total)}%"
                } else {
                    formatBytes(file.done)
                }
                val line = if (file.status == FileStatus.Retrying) "Retrying: ${file.message}"
                else "$sizeText · ${formatBytes(file.speed.toLong())}/s"
                Text(line, style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            FileStatus.Done -> Text("Done · ${formatBytes(file.done)}", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.primary)
            FileStatus.Skipped -> Text("Skipped: ${file.message}", style = MaterialTheme.typography.bodySmall)
            FileStatus.Failed -> Text("Failed: ${file.message}", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error)
        }
        Spacer(Modifier.height(4.dp))
    }
}

private fun paste(context: Context) {
    val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    val text = clipboard.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(context)?.toString()
    if (text.isNullOrBlank()) return
    val current = DownloadState.draft.value.trimEnd()
    DownloadState.draft.value = if (current.isEmpty()) text.trim() else current + "\n" + text.trim()
}
