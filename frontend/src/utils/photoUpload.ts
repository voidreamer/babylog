import { Capacitor } from '@capacitor/core';
import { resizeImage } from './imageResize';
import { api } from '../api/client';

/**
 * Pick a photo from camera or gallery.
 * On native: uses Capacitor Camera plugin (dynamically imported).
 * On web: creates a hidden file input.
 */
export async function pickPhoto(): Promise<File | null> {
    if (Capacitor.isNativePlatform()) {
        try {
            const { Camera, CameraResultType, CameraSource } = await import('@capacitor/camera');
            const photo = await Camera.getPhoto({
                resultType: CameraResultType.Uri,
                source: CameraSource.Prompt,
                quality: 90,
                allowEditing: true,
                width: 512,
                height: 512,
            });

            if (!photo.webPath) return null;

            const response = await fetch(photo.webPath);
            const blob = await response.blob();
            return new File([blob], 'photo.jpg', { type: 'image/jpeg' });
        } catch {
            // User cancelled or plugin not available
            return null;
        }
    }

    // Web fallback: hidden file input
    return new Promise((resolve) => {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = 'image/*';
        input.onchange = () => {
            const file = input.files?.[0] || null;
            resolve(file);
        };
        // Handle cancel (no file selected)
        input.addEventListener('cancel', () => resolve(null));
        input.click();
    });
}

/**
 * Resize and upload a profile photo, and show it on the baby.
 */
export async function uploadProfilePhoto(file: File, babyId: number): Promise<void> {
    // Resize to 512px max, 0.85 quality
    const resized = await resizeImage(file, 512, 0.85);
    const url = await api.uploadPhoto(babyId, resized);
    await api.updateBaby(babyId, { profile_photo_url: url });
}
