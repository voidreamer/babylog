import Foundation
import Capacitor
import WidgetKit

/// Bridges the React/Capacitor app to the App Group container, shared Keychain,
/// and WidgetKit. Lets widgets and App Intents see auth + selected baby state,
/// and lets the main app drain the pending-action queue written by extensions.
@objc(BabylogBridge)
public class BabylogBridge: CAPPlugin {

    @objc func setSession(_ call: CAPPluginCall) {
        guard
            let token = call.getString("token"),
            let apiBaseUrl = call.getString("apiBaseUrl")
        else {
            call.reject("Missing required session fields")
            return
        }

        do {
            try SharedKeychain.write(key: SharedKeys.token, value: token)
        } catch {
            call.reject("Keychain write failed: \(error.localizedDescription)")
            return
        }
        SharedDefaults.suite?.set(apiBaseUrl, forKey: SharedKeys.apiBaseUrl)

        WidgetCenter.shared.reloadAllTimelines()
        call.resolve()
    }

    @objc func clearSession(_ call: CAPPluginCall) {
        try? SharedKeychain.delete(key: SharedKeys.token)
        // Keep apiBaseUrl — it's not a secret.
        WidgetCenter.shared.reloadAllTimelines()
        call.resolve()
    }

    @objc func setSelectedBaby(_ call: CAPPluginCall) {
        guard let babyId = call.getInt("babyId"),
              let babyName = call.getString("babyName") else {
            call.reject("babyId and babyName required")
            return
        }
        let defaults = SharedDefaults.suite
        defaults?.set(babyId, forKey: SharedKeys.selectedBabyId)
        defaults?.set(babyName, forKey: SharedKeys.selectedBabyName)
        WidgetCenter.shared.reloadAllTimelines()
        call.resolve()
    }

    @objc func drainPendingActions(_ call: CAPPluginCall) {
        let actions = PendingQueue.drain()
        let payload: [[String: Any]] = actions.map { $0.toDictionary() }
        call.resolve(["actions": payload])
    }
}
