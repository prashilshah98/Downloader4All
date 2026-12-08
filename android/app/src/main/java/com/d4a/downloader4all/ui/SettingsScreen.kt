package com.d4a.downloader4all.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.d4a.downloader4all.AppSettings
import com.d4a.downloader4all.SettingsStore
import kotlinx.coroutines.launch

/** The command line's options; every change is saved immediately. */
@Composable
fun SettingsScreen(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    // Edited locally (so typing stays smooth) and saved on every change.
    var settings by remember { mutableStateOf<AppSettings?>(null) }
    LaunchedEffect(Unit) { settings = SettingsStore.load(context) }
    val s = settings ?: return
    fun save(new: AppSettings) {
        settings = new
        scope.launch { SettingsStore.save(context, new) }
    }

    Column(
        modifier = modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        OutlinedTextField(
            value = s.dest, onValueChange = { save(s.copy(dest = it)) },
            label = { Text("Download folder") }, modifier = Modifier.fillMaxWidth(), singleLine = true,
        )
        TextButton(onClick = { save(s.copy(dest = AppSettings.defaultDest())) }) { Text("Use Download/Downloader4All") }

        NumberField("Files at the same time", s.workers) { save(s.copy(workers = it)) }
        NumberField("Connections per large file (1 = off)", s.connections) { save(s.copy(connections = it)) }
        NumberField("Attempts per file", s.retries) { save(s.copy(retries = it)) }
        NumberField("Speed limit in KB/s (0 = none)", s.rateLimitKbps) { save(s.copy(rateLimitKbps = it)) }

        OutlinedTextField(
            value = s.include, onValueChange = { save(s.copy(include = it)) },
            label = { Text("Only files whose names contain") }, supportingText = { Text("Words separated by spaces") },
            modifier = Modifier.fillMaxWidth(), singleLine = true,
        )
        OutlinedTextField(
            value = s.ignore, onValueChange = { save(s.copy(ignore = it)) },
            label = { Text("Skip files whose names contain") }, supportingText = { Text("Words separated by spaces") },
            modifier = Modifier.fillMaxWidth(), singleLine = true,
        )

        SwitchRow("Folder per site (gofile, mega, …)", s.siteFolders) { save(s.copy(siteFolders = it)) }
        SwitchRow("Folder per album / shared folder", s.linkFolders) { save(s.copy(linkFolders = it)) }

        OutlinedTextField(
            value = s.password, onValueChange = { save(s.copy(password = it)) },
            label = { Text("Default password (gofile, Koofr)") },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier.fillMaxWidth(), singleLine = true,
        )
        OutlinedTextField(
            value = s.gofileToken, onValueChange = { save(s.copy(gofileToken = it)) },
            label = { Text("gofile account token (optional)") },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier.fillMaxWidth(), singleLine = true,
        )
        Text(
            "Supported: gofile, Filester, Bunkr, Koofr and MEGA links. Run the same links again to " +
                "resume; finished files are skipped.",
            style = MaterialTheme.typography.bodySmall,
        )
    }
}

@Composable
private fun NumberField(label: String, value: Int, onChange: (Int) -> Unit) {
    OutlinedTextField(
        value = value.toString(),
        onValueChange = { text -> onChange(text.filter(Char::isDigit).take(6).toIntOrNull() ?: 0) },
        label = { Text(label) },
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth(),
        singleLine = true,
    )
}

@Composable
private fun SwitchRow(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = onChange)
    }
}
