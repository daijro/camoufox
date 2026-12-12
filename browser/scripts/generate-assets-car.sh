#!/bin/bash
# Compiles Assets.car for macOS builds from the branding's Assets.xcassets,
# which scripts/gen-branding-icons.py writes at every size the app icon needs.
# This script must be run on macOS (requires actool from Xcode)

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRANDING_DIR="$SCRIPT_DIR/../additions/browser/branding/camoucat"
XCASSETS_DIR="$BRANDING_DIR/Assets.xcassets"
OUTPUT_FILE="$BRANDING_DIR/Assets.car"

# Check if running on macOS
if [[ "$(uname)" != "Darwin" ]]; then
    echo "Warning: Assets.car can only be generated on macOS."
    echo "Using existing Assets.car if available, or copying from official branding."

    # If Assets.car doesn't exist, try to copy from official branding
    if [[ ! -f "$OUTPUT_FILE" ]]; then
        OFFICIAL_ASSETS="$SCRIPT_DIR/../camoufox-*/browser/branding/official/Assets.car"
        if ls $OFFICIAL_ASSETS 1>/dev/null 2>&1; then
            cp $(ls $OFFICIAL_ASSETS | head -1) "$OUTPUT_FILE"
            echo "Copied Assets.car from official branding."
        else
            echo "Error: No Assets.car available and cannot generate on non-macOS."
            exit 1
        fi
    fi
    exit 0
fi

# Check for actool. actool ships with full Xcode, NOT Command Line Tools alone.
# If only the CLT is active, fall back to an existing Assets.car instead of erroring.
if ! xcrun --find actool &>/dev/null 2>&1; then
    echo "Warning: actool not available (full Xcode is required to generate Assets.car)."
    if [[ -f "$OUTPUT_FILE" ]]; then
        echo "Using existing Assets.car at $OUTPUT_FILE."
        exit 0
    fi
    OFFICIAL_ASSETS=("$SCRIPT_DIR"/../camoufox-*/browser/branding/official/Assets.car)
    if [[ -f "${OFFICIAL_ASSETS[0]}" ]]; then
        cp "${OFFICIAL_ASSETS[0]}" "$OUTPUT_FILE"
        echo "Copied Assets.car from official branding."
        exit 0
    fi
    echo "Error: actool not found and no fallback Assets.car available."
    echo "Install full Xcode from the App Store, or place an Assets.car at $OUTPUT_FILE."
    exit 1
fi

ACTOOL=$(xcrun --find actool)

echo "Compiling Assets.car from $XCASSETS_DIR..."

# Generate Assets.car using actool
TEMP_DIR=$(mktemp -d)
"$ACTOOL" \
    --compile "$TEMP_DIR" \
    --platform macosx \
    --minimum-deployment-target 10.15 \
    --app-icon AppIcon \
    --output-partial-info-plist "$TEMP_DIR/Info.plist" \
    "$XCASSETS_DIR"

# Move the generated Assets.car
if [[ -f "$TEMP_DIR/Assets.car" ]]; then
    mv "$TEMP_DIR/Assets.car" "$OUTPUT_FILE"
    echo "Successfully generated: $OUTPUT_FILE"
else
    echo "Error: Failed to generate Assets.car"
    rm -rf "$TEMP_DIR"
    exit 1
fi

# Cleanup
rm -rf "$TEMP_DIR"

echo "Done!"
