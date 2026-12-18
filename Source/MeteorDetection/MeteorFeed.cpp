#include "MeteorFeed.h"
#include "HAL/FileManager.h"
#include "Misc/Char.h"
#include "Serialization/Archive.h"

namespace
{
    constexpr float LegacyBlockSeconds = 16384.0f / 240000.0f;
    constexpr float FmBlockSeconds = 65536.0f / 1024000.0f;

    bool IsDigitsOnly(const FString& Text)
    {
        if (Text.IsEmpty())
        {
            return false;
        }
        for (TCHAR Ch : Text)
        {
            if (!FChar::IsDigit(Ch))
            {
                return false;
            }
        }
        return true;
    }

    bool IsDigitOrUnderscoreSuffix(const FString& Text)
    {
        if (Text.IsEmpty())
        {
            return false;
        }
        bool bHasDigit = false;
        for (TCHAR Ch : Text)
        {
            if (FChar::IsDigit(Ch))
            {
                bHasDigit = true;
            }
            else if (Ch != TEXT('_'))
            {
                return false;
            }
        }
        return bHasDigit;
    }
}

bool FMeteorEvent::Parse(const FString& Line, bool bTest, FMeteorEvent& Out)
{
    TArray<FString> Fields;
    Line.ParseIntoArray(Fields, TEXT(","), false);
    if (Fields.Num() != 6 || Fields[0].IsEmpty() || Fields[1].IsEmpty())
    {
        return false;
    }

    const FString& RowId = Fields[0];
    bool bValidId = false;
    bool bLegacyId = false;

    if (bTest)
    {
        if (RowId.StartsWith(TEXT("Test_"), ESearchCase::CaseSensitive))
        {
            bValidId = IsDigitOrUnderscoreSuffix(RowId.RightChop(5));
        }
        else if (RowId.StartsWith(TEXT("Test"), ESearchCase::CaseSensitive))
        {
            bLegacyId = IsDigitsOnly(RowId.RightChop(4));
            bValidId = bLegacyId;
        }
    }
    else
    {
        if (RowId.StartsWith(TEXT("FM_"), ESearchCase::CaseSensitive))
        {
            bValidId = IsDigitOrUnderscoreSuffix(RowId.RightChop(3));
        }
        else if (RowId.StartsWith(TEXT("Meteor_"), ESearchCase::CaseSensitive))
        {
            bValidId = IsDigitOrUnderscoreSuffix(RowId.RightChop(7));
        }
        else if (RowId.StartsWith(TEXT("Meteor"), ESearchCase::CaseSensitive))
        {
            bLegacyId = IsDigitsOnly(RowId.RightChop(6));
            bValidId = bLegacyId;
        }
    }

    if (!bValidId || !IsDigitsOnly(Fields[2]))
    {
        return false;
    }

    FMeteorEvent Event;
    Event.Id = RowId;
    Event.Timestamp = Fields[1];
    Event.Blocks = FCString::Atoi(*Fields[2]);
    // Matches MAX_METEOR_BLOCKS = 156 (~10 s) in meteor_detector_fm.py.
    if (Event.Blocks < 2 || Event.Blocks > 156)
    {
        return false;
    }
    Event.BlockSeconds = bLegacyId ? LegacyBlockSeconds : FmBlockSeconds;
    Event.bUtcTimestamp = Event.Timestamp.EndsWith(TEXT("Z")) || Event.Timestamp.Contains(TEXT(".")) || !bLegacyId;

    for (int32 Index = 3; Index < 6; ++Index)
    {
        if (!Fields[Index].IsNumeric())
        {
            return false;
        }
    }
    Event.PeakDb = FCString::Atof(*Fields[3]);
    Event.MarginDb = FCString::Atof(*Fields[4]);
    Event.FloorDb = FCString::Atof(*Fields[5]);
    if (!FMath::IsFinite(Event.PeakDb) || !FMath::IsFinite(Event.MarginDb) ||
        !FMath::IsFinite(Event.FloorDb) || Event.MarginDb < 0.0f)
    {
        return false;
    }
    Out = MoveTemp(Event);
    return true;
}

void FMeteorFeed::Open(const FString& FilePath, bool bSynthetic)
{
    Path = FilePath;
    bTest = bSynthetic;
    // Start at the end. A previous night's log is available separately in replay.
    Offset = FMath::Max<int64>(0, IFileManager::Get().FileSize(*Path));
    Anchor.Reset();
    if (Offset > 0)
    {
        TUniquePtr<FArchive> File(IFileManager::Get().CreateFileReader(*Path, FILEREAD_AllowWrite));
        if (File && File->TotalSize() >= Offset)
        {
            Anchor.SetNumUninitialized(FMath::Min<int64>(64, Offset));
            File->Seek(Offset - Anchor.Num());
            File->Serialize(Anchor.GetData(), Anchor.Num());
            if (File->IsError())
            {
                Anchor.Reset();
            }
        }
    }
}

void FMeteorFeed::Poll(TArray<FMeteorEvent>& Out)
{
    if (IFileManager::Get().FileSize(*Path) < 0)
    {
        return;
    }
    TUniquePtr<FArchive> File(IFileManager::Get().CreateFileReader(*Path, FILEREAD_AllowWrite));
    if (!File)
    {
        return;
    }
    const int64 Size = File->TotalSize();
    // Check a short suffix for replacement even when the new file is longer.
    bool bReset = Size < Offset;
    if (!bReset && !Anchor.IsEmpty())
    {
        uint8 Previous[64];
        File->Seek(Offset - Anchor.Num());
        File->Serialize(Previous, Anchor.Num());
        if (File->IsError())
        {
            return;
        }
        bReset = FMemory::Memcmp(Previous, Anchor.GetData(), Anchor.Num()) != 0;
    }
    if (bReset)
    {
        Offset = 0;
        Anchor.Reset();
    }
    if (Size <= Offset)
    {
        return;
    }
    constexpr int32 MaxRead = 64 * 1024;
    const int32 Count = static_cast<int32>(FMath::Min<int64>(Size - Offset, MaxRead));
    TArray<uint8> Bytes;
    Bytes.SetNumUninitialized(Count);
    File->Seek(Offset);
    File->Serialize(Bytes.GetData(), Count);
    if (File->IsError())
    {
        return;
    }

    int32 Start = 0;
    for (int32 Index = 0; Index < Count; ++Index)
    {
        if (Bytes[Index] != '\n')
        {
            continue;
        }
        FUTF8ToTCHAR Text(reinterpret_cast<const ANSICHAR*>(Bytes.GetData() + Start), Index - Start);
        const FString Line(Text.Length(), Text.Get());
        FMeteorEvent Event;
        if (FMeteorEvent::Parse(Line.TrimEnd(), bTest, Event))
        {
            Out.Add(MoveTemp(Event));
        }
        Start = Index + 1;
    }

    // Leave an unfinished line on disk to be read on the next poll.
    if (Start == 0 && Count == MaxRead)
    {
        Start = Count; // Skip a damaged, oversized line instead of stalling.
    }
    if (Start > 0)
    {
        Offset += Start;
        Anchor.SetNumUninitialized(FMath::Min(64, Start));
        FMemory::Memcpy(Anchor.GetData(), Bytes.GetData() + Start - Anchor.Num(), Anchor.Num());
    }
}
