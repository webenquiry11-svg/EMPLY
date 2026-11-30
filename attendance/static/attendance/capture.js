(() => {
    const dialog = document.getElementById("attendance-capture-dialog");
    const form = document.querySelector("[data-attendance-capture-form]");
    const container = document.getElementById("attendance-activity-container");
    const trackingStatus = document.getElementById("attendance-location-tracking-status");
    if (!dialog || !form || !container || !trackingStatus) return;

    const video = form.querySelector("[data-attendance-camera]");
    const preview = form.querySelector("[data-attendance-preview]");
    const videoWrap = form.querySelector(".attendance-capture__video-wrap");
    const canvas = form.querySelector("[data-attendance-canvas]");
    const photoFile = form.querySelector("[data-attendance-photo-file]");
    const latitudeInput = form.querySelector("[data-attendance-latitude]");
    const longitudeInput = form.querySelector("[data-attendance-longitude]");
    const accuracyInput = form.querySelector("[data-attendance-accuracy]");
    const locationNameInput = form.querySelector("[data-attendance-location-name]");
    const locationProofInput = form.querySelector("[data-attendance-location-proof]");
    const locationCard = form.querySelector("[data-attendance-location]");
    const locationStatus = form.querySelector("[data-attendance-location-status]");
    const locationCoordinates = form.querySelector("[data-attendance-location-coordinates]");
    const retryLocationButton = form.querySelector("[data-attendance-location-retry]");
    const status = form.querySelector("[data-attendance-capture-status]");
    const takePhotoButton = form.querySelector("[data-attendance-take-photo]");
    const submitButton = form.querySelector("[data-attendance-capture-submit]");
    const consentCheckbox = form.querySelector("[data-attendance-capture-consent]");

    const maxLocationAccuracyMeters = 1000;
    const targetLocationAccuracyMeters = 100;
    const locationAccuracyWaitMs = 12_000;
    let cameraStream = null;
    let capturedBlob = null;
    let previewUrl = null;
    let location = null;
    let locationName = "";
    let positionWatchId = null;
    let activeActivityId = null;
    let lastSentPosition = null;
    let lastSentAt = 0;
    const message = (key, fallback) => form.dataset[key] || fallback;

    function setStatus(text, isError = false) {
        status.textContent = text;
        status.classList.toggle("is-error", isError);
    }

    function stopCamera() {
        if (cameraStream) {
            cameraStream.getTracks().forEach((track) => track.stop());
            cameraStream = null;
        }
        video.srcObject = null;
    }

    function clearCapture() {
        stopCamera();
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = null;
        capturedBlob = null;
        location = null;
        photoFile.value = "";
        latitudeInput.value = "";
        longitudeInput.value = "";
        accuracyInput.value = "";
        locationNameInput.value = "";
        locationProofInput.value = "";
        locationName = "";
        locationCard.hidden = true;
        locationCard.classList.remove("is-error");
        locationCard.classList.remove("is-warning");
        locationStatus.textContent = message("locationWaiting", "Getting your current location...");
        locationCoordinates.textContent = "";
        retryLocationButton.hidden = true;
        preview.removeAttribute("src");
        preview.hidden = true;
        videoWrap.classList.remove("is-preview");
        video.hidden = false;
        consentCheckbox.checked = false;
        takePhotoButton.disabled = true;
        submitButton.disabled = true;
    }

    function updateSubmitButton() {
        submitButton.disabled = !capturedBlob || !location || !locationProofInput.value
            || !consentCheckbox.checked;
    }

    function showTrackingStatus(text, isError = false) {
        trackingStatus.textContent = text;
        trackingStatus.hidden = !text;
        trackingStatus.classList.toggle("is-error", isError);
    }

    function stopTracking() {
        if (positionWatchId !== null && navigator.geolocation) {
            navigator.geolocation.clearWatch(positionWatchId);
        }
        positionWatchId = null;
        activeActivityId = null;
        lastSentPosition = null;
        lastSentAt = 0;
        showTrackingStatus("");
    }

    function distanceMeters(a, b) {
        const radians = (degrees) => degrees * Math.PI / 180;
        const latitudeDelta = radians(b.latitude - a.latitude);
        const longitudeDelta = radians(b.longitude - a.longitude);
        const value = Math.sin(latitudeDelta / 2) ** 2
            + Math.cos(radians(a.latitude)) * Math.cos(radians(b.latitude))
            * Math.sin(longitudeDelta / 2) ** 2;
        return 6_371_000 * 2 * Math.asin(Math.min(1, Math.sqrt(value)));
    }

    async function sendLocationSample(position, activityButton) {
        const current = {
            latitude: position.coords.latitude,
            longitude: position.coords.longitude,
            accuracy: position.coords.accuracy,
        };
        if (current.accuracy > maxLocationAccuracyMeters) {
            showTrackingStatus(message("locationInaccurate", "Location accuracy is too low to record a route point."), true);
            return;
        }
        const now = Date.now();
        if (
            lastSentPosition
            && now - lastSentAt < 30_000
            && distanceMeters(lastSentPosition, current) < 100
        ) return;
        lastSentAt = now;
        lastSentPosition = current;

        const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]")?.value;
        try {
            const response = await fetch(activityButton.dataset.locationSampleUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfToken,
                },
                body: JSON.stringify(current),
            });
            if (!response.ok) throw new Error("Location sample was rejected.");
            await response.json();
            showTrackingStatus(message("trackingActive", "Location recording is active while this page is open."));
        } catch (_error) {
            showTrackingStatus(message("trackingError", "Location recording stopped."), true);
        }
    }

    function startTracking(activityButton) {
        const activityId = activityButton.dataset.activityId;
        if (!activityId || !activityButton.dataset.locationSampleUrl) {
            showTrackingStatus(message("trackingUnavailable", "Location recording is unavailable for this attendance session."), true);
            return;
        }
        if (document.hidden) {
            showTrackingStatus(message("trackingPaused", "Location recording is paused while this page is hidden."));
            return;
        }
        if (!navigator.geolocation) {
            showTrackingStatus(message("trackingError", "Location is unavailable in this browser."), true);
            return;
        }
        if (activeActivityId === activityId && positionWatchId !== null) return;
        stopTracking();
        activeActivityId = activityId;
        showTrackingStatus(message("trackingActive", "Location recording is active while this page is open."));
        positionWatchId = navigator.geolocation.watchPosition(
            (position) => sendLocationSample(position, activityButton),
            () => {
                if (positionWatchId !== null) navigator.geolocation.clearWatch(positionWatchId);
                positionWatchId = null;
                showTrackingStatus(message("trackingError", "Location recording stopped."), true);
            },
            { enableHighAccuracy: true, maximumAge: 15_000, timeout: 20_000 },
        );
    }

    function syncTracking() {
        const activeButton = container.querySelector('[data-attendance-capture="check-out"]');
        if (activeButton) startTracking(activeButton);
        else stopTracking();
    }

    async function startCamera() {
        if (!navigator.mediaDevices?.getUserMedia) {
            setStatus(message("cameraUnavailable", "Camera access requires a supported browser and secure connection."), true);
            return;
        }
        setStatus(message("cameraRequest", "Requesting camera access..."));
        try {
            const stream = await navigator.mediaDevices.getUserMedia({
                audio: false,
                video: {
                    facingMode: "user",
                    width: { ideal: 1920 },
                    height: { ideal: 1080 },
                    frameRate: { ideal: 30, max: 30 },
                },
            });
            if (!dialog.open) {
                stream.getTracks().forEach((track) => track.stop());
                return;
            }
            cameraStream = stream;
            video.srcObject = cameraStream;
            await video.play();
            takePhotoButton.disabled = false;
            setStatus("");
        } catch (_error) {
            stopCamera();
            setStatus(message("cameraError", "Camera permission is needed to take an attendance photo."), true);
        }
    }

    function acquireLocation() {
        return new Promise((resolve, reject) => {
            if (!navigator.geolocation) {
                reject(new Error(message("locationError", "Location is unavailable in this browser.")));
                return;
            }
            let watchId = null;
            let bestPosition = null;
            let finished = false;
            const timeoutId = window.setTimeout(() => {
                if (
                    bestPosition
                    && bestPosition.coords.accuracy <= maxLocationAccuracyMeters
                ) {
                    finish(resolve, {
                        latitude: bestPosition.coords.latitude,
                        longitude: bestPosition.coords.longitude,
                        accuracy: bestPosition.coords.accuracy,
                    });
                    return;
                }
                if (bestPosition) {
                    const error = new Error(
                        message("locationAccuracyWeak", "GPS accuracy is still ±{accuracy} m. Turn on precise location and try again.")
                            .replace("{accuracy}", String(Math.round(bestPosition.coords.accuracy))),
                    );
                    error.locationAccuracy = true;
                    finish(reject, error);
                    return;
                }
                finish(reject, new Error(message("locationError", "Location permission is needed to continue.")));
            }, locationAccuracyWaitMs);

            function finish(callback, value) {
                if (finished) return;
                finished = true;
                window.clearTimeout(timeoutId);
                if (watchId !== null) navigator.geolocation.clearWatch(watchId);
                callback(value);
            }

            locationStatus.textContent = message("locationRequest", "Waiting for your current location...");
            watchId = navigator.geolocation.watchPosition(
                (position) => {
                    if (!bestPosition || position.coords.accuracy < bestPosition.coords.accuracy) {
                        bestPosition = position;
                    }
                    if (position.coords.accuracy <= targetLocationAccuracyMeters) {
                        locationCard.classList.remove("is-warning");
                        finish(resolve, {
                            latitude: position.coords.latitude,
                            longitude: position.coords.longitude,
                            accuracy: position.coords.accuracy,
                        });
                        return;
                    }
                    locationStatus.textContent =
                        message("locationImproving", "Getting a more accurate GPS reading (±{accuracy} m)...")
                            .replace("{accuracy}", String(Math.round(bestPosition.coords.accuracy)));
                    locationCoordinates.textContent =
                        message("locationAccuracyWait", "Please keep location turned on while we improve accuracy.");
                    locationCard.classList.toggle(
                        "is-warning",
                        bestPosition.coords.accuracy > maxLocationAccuracyMeters,
                    );
                },
                (error) => {
                    if (error.code === 1) {
                        finish(reject, new Error(message("locationError", "Location permission is needed to continue.")));
                    }
                },
                { enableHighAccuracy: true, maximumAge: 0, timeout: 30_000 },
            );
        });
    }

    async function captureCurrentLocation() {
        location = null;
        locationName = "";
        locationCard.hidden = false;
        locationCard.classList.remove("is-error");
        locationCard.classList.remove("is-warning");
        locationStatus.textContent = message("locationWaiting", "Getting your current location...");
        locationCoordinates.textContent = "";
        retryLocationButton.hidden = true;
        setStatus("");
        updateSubmitButton();
        try {
            location = await acquireLocation();
            latitudeInput.value = String(location.latitude);
            longitudeInput.value = String(location.longitude);
            accuracyInput.value = String(location.accuracy);
            locationStatus.textContent = message("locationLookupWaiting", "Finding the place name from your GPS location...");
            const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]")?.value;
            const response = await fetch(form.dataset.locationLookupUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfToken,
                },
                body: JSON.stringify(location),
            });
            const result = await response.json();
            if (!response.ok) {
                throw new Error(result.error || message("locationLookupError", "The local address lookup is unavailable."));
            }
            locationName = typeof result.location_name === "string"
                ? result.location_name.trim()
                : "";
            if (typeof result.location_proof !== "string" || !result.location_proof) {
                throw new Error(message("locationLookupError", "The local address lookup is unavailable."));
            }
            locationNameInput.value = locationName;
            locationProofInput.value = result.location_proof;
            if (locationName) {
                locationStatus.textContent = locationName;
                locationCard.classList.remove("is-warning");
            } else {
                locationStatus.textContent = message(
                    "locationNameUnavailable",
                    "The place name is unavailable right now; GPS coordinates and accuracy will still be saved.",
                );
                locationCard.classList.add("is-warning");
            }
            locationCoordinates.textContent =
                `${location.latitude.toFixed(6)}, ${location.longitude.toFixed(6)} · ±${Math.round(location.accuracy)} m`;
            setStatus("");
        } catch (error) {
            location = null;
            locationName = "";
            locationNameInput.value = "";
            locationProofInput.value = "";
            locationStatus.textContent =
                error.message || message("locationNameError", "Could not find a mapped place name here.");
            retryLocationButton.hidden = false;
            locationCard.classList.toggle("is-warning", Boolean(error.locationAccuracy));
            locationCard.classList.toggle("is-error", !error.locationAccuracy);
            setStatus("");
        }
        updateSubmitButton();
    }

    document.addEventListener("click", async (event) => {
        const button = event.target.closest("[data-attendance-capture]");
        if (!button || !container.contains(button)) return;
        event.preventDefault();
        clearCapture();
        form.setAttribute("hx-post", button.dataset.attendanceUrl);
        if (window.htmx) htmx.process(form);
        form.dataset.action = button.dataset.attendanceCapture;
        document.getElementById("attendance-capture-title").textContent =
            form.dataset.action === "check-out"
                ? message("checkoutTitle", "Check-out photo")
                : message("checkinTitle", "Check-in photo");
        submitButton.textContent =
            form.dataset.action === "check-out"
                ? message("checkoutButton", "Confirm check-out")
                : message("checkinButton", "Confirm check-in");
        setStatus("");
        dialog.showModal();
        await startCamera();
    });

    takePhotoButton.addEventListener("click", () => {
        if (!video.videoWidth || !video.videoHeight) {
            setStatus(message("cameraError", "Camera is not ready yet."), true);
            return;
        }
        const sourceAspectRatio = video.videoWidth / video.videoHeight;
        const targetAspectRatio = video.clientWidth / video.clientHeight;
        let sourceX = 0;
        let sourceY = 0;
        let sourceWidth = video.videoWidth;
        let sourceHeight = video.videoHeight;
        if (sourceAspectRatio > targetAspectRatio) {
            sourceWidth = video.videoHeight * targetAspectRatio;
            sourceX = (video.videoWidth - sourceWidth) / 2;
        } else {
            sourceHeight = video.videoWidth / targetAspectRatio;
            sourceY = (video.videoHeight - sourceHeight) / 2;
        }
        const scale = Math.min(1, 1920 / Math.max(sourceWidth, sourceHeight));
        canvas.width = Math.round(sourceWidth * scale);
        canvas.height = Math.round(sourceHeight * scale);
        const context = canvas.getContext("2d");
        context.translate(canvas.width, 0);
        context.scale(-1, 1);
        context.drawImage(
            video,
            sourceX,
            sourceY,
            sourceWidth,
            sourceHeight,
            0,
            0,
            canvas.width,
            canvas.height,
        );
        canvas.toBlob((blob) => {
            if (!blob) {
                setStatus(message("cameraError", "Could not capture the photo. Try again."), true);
                return;
            }
            capturedBlob = blob;
            if (previewUrl) URL.revokeObjectURL(previewUrl);
            previewUrl = URL.createObjectURL(blob);
            preview.src = previewUrl;
            preview.hidden = false;
            videoWrap.classList.add("is-preview");
            video.hidden = true;
            takePhotoButton.disabled = true;
            stopCamera();
            const transfer = new DataTransfer();
            transfer.items.add(new File([capturedBlob], "attendance-photo.jpg", { type: "image/jpeg" }));
            photoFile.files = transfer.files;
            setStatus(message("photoReady", "Photo captured. Confirm to share your current location."));
            captureCurrentLocation();
        }, "image/jpeg", 0.92);
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!capturedBlob) {
            setStatus(message("photoRequired", "Take a photo before continuing."), true);
            return;
        }
        if (!location) {
            setStatus(message("locationError", "Location permission is needed to continue."), true);
            return;
        }
        if (!consentCheckbox.checked) {
            setStatus(message("consentRequired", "Please confirm the attendance photo and location notice."), true);
            return;
        }
        if (!window.htmx) {
            setStatus(message("htmxUnavailable", "The attendance form could not be submitted. Refresh the page and try again."), true);
            return;
        }
        submitButton.disabled = true;
        htmx.trigger(form, "attendance-capture-submit");
    });

    consentCheckbox.addEventListener("change", updateSubmitButton);
    retryLocationButton.addEventListener("click", captureCurrentLocation);

    document.addEventListener("htmx:afterRequest", (event) => {
        if (event.detail.elt !== form || !event.detail.successful) return;
        dialog.close();
    });
    document.addEventListener("htmx:responseError", (event) => {
        if (event.detail.elt !== form) return;
        const responseText = event.detail.xhr?.responseText?.trim();
        setStatus(responseText || message("saveError", "Attendance could not be saved. Please try again."), true);
        updateSubmitButton();
    });
    dialog.addEventListener("close", () => {
        clearCapture();
    });
    dialog.querySelector("[data-attendance-capture-close]").addEventListener("click", () => dialog.close());
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
            if (positionWatchId !== null && navigator.geolocation) navigator.geolocation.clearWatch(positionWatchId);
            positionWatchId = null;
            showTrackingStatus(message("trackingPaused", "Location recording is paused while this page is hidden."));
        } else {
            syncTracking();
        }
    });
    document.addEventListener("htmx:afterSwap", (event) => {
        if (event.detail.target === container) syncTracking();
    });
    window.addEventListener("pagehide", stopTracking);
    window.addEventListener("pageshow", syncTracking);
    syncTracking();
})();
