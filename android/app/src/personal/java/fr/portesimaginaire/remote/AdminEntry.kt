package fr.portesimaginaire.remote

import android.app.Activity
import android.content.Intent

internal fun Activity.administrationEntry(): (() -> Unit) = {
    startActivity(Intent(this, StoryAdminActivity::class.java))
}
