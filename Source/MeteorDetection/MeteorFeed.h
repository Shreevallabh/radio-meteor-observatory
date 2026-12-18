#pragma once

#include "CoreMinimal.h"

// Shared 6-column CSV schema across 240 kS/s legacy and 1.024 MS/s FM detectors.
struct FMeteorEvent
{
    FString Id;
    FString Timestamp;
    int32 Blocks = 0;
    float BlockSeconds = 65536.0f / 1024000.0f;
    float PeakDb = 0.0f;
    float MarginDb = 0.0f;
    float FloorDb = 0.0f;
    bool bUtcTimestamp = true;

    float ReportedSeconds() const { return Blocks * BlockSeconds; }
    static bool Parse(const FString& Line, bool bTest, FMeteorEvent& Out);
};

// The writer may be halfway through a record when the editor polls the file.
class FMeteorFeed
{
public:
    void Open(const FString& FilePath, bool bSynthetic);
    void Poll(TArray<FMeteorEvent>& Out);

private:
    FString Path;
    bool bTest = false;
    int64 Offset = 0;
    TArray<uint8> Anchor;
};
