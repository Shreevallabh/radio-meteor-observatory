#include "../MeteorFeed.h"

#if WITH_DEV_AUTOMATION_TESTS
#include "HAL/FileManager.h"
#include "Misc/AutomationTest.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(FMeteorFeedTest, "MeteorDetection.CSV.Follow",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FMeteorFeedTest::RunTest(const FString& Parameters)
{
    const FString Path = FPaths::CreateTempFilename(*FPaths::ProjectSavedDir(), TEXT("Feed"), TEXT(".csv"));
    const FString Old = TEXT("Meteor1,2026-08-12 22:26:46,19,-6.44,0.37,-7.81\r\n");
    const FString Marker = TEXT("Test1,2026-12-12T10:00:00.000Z,5,-13.80,0.20,-15.00");
    auto Write = [&Path](const FString& Text, uint32 Flags = 0)
    {
        return FFileHelper::SaveStringToFile(Text, *Path, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM,
            &IFileManager::Get(), Flags);
    };

    FMeteorFeed Feed;
    TArray<FMeteorEvent> Rows;
    TestTrue(TEXT("Write previous session"), Write(Old));
    Feed.Open(Path, false);
    Feed.Poll(Rows);
    TestEqual(TEXT("Existing history is not live"), Rows.Num(), 0);
    Write(TEXT("# SESSION START\nMeteor2,2026-12-12T10:00:00.000Z,2,-14.00,"), FILEWRITE_Append);
    Feed.Poll(Rows);
    TestEqual(TEXT("Wait for complete line"), Rows.Num(), 0);
    Write(TEXT("0.00,-15.00\r\n") + Marker + TEXT("\n"), FILEWRITE_Append);
    Feed.Poll(Rows);
    Feed.Poll(Rows);
    TestEqual(TEXT("Keep zero rounded margins, ignore tests, never duplicate"), Rows.Num(), 1);
    Write(Old);
    Feed.Poll(Rows);
    TestEqual(TEXT("Recover after truncation"), Rows.Num(), 2);
    FMeteorEvent Event;
    TestTrue(TEXT("Recognize synthetic input"), FMeteorEvent::Parse(Marker, true, Event));
    TestTrue(TEXT("Legacy candidate timing"), FMeteorEvent::Parse(Old.TrimEnd(), false, Event));
    TestFalse(TEXT("Legacy clock is local"), Event.bUtcTimestamp);
    TestTrue(TEXT("Legacy block width is 240 kS/s"), FMath::IsNearlyEqual(Event.BlockSeconds, 16384.0f / 240000.0f));

    TestTrue(TEXT("Curated Geminids row"), FMeteorEvent::Parse(TEXT("Meteor_11,2026-12-15 10:23:41.489,27,-54.05,3.96,-59.01"), false, Event));
    TestTrue(TEXT("Geminids row uses UTC"), Event.bUtcTimestamp);
    TestTrue(TEXT("Live FM burst up to 156 blocks"), FMeteorEvent::Parse(TEXT("FM_20261215_003929_0037,2026-12-15 10:23:43.748,54,-54.22,3.80,-59.01"), false, Event));
    TestTrue(TEXT("FM block width is 64 ms"), FMath::IsNearlyEqual(Event.ReportedSeconds(), 54.0f * 0.064f, 0.001f));
    TestTrue(TEXT("FM synthetic marker"), FMeteorEvent::Parse(TEXT("Test_20261213_225204_1,2026-12-14 03:52:04.100,4,-55.00,1.00,-56.00"), true, Event));
    TestFalse(TEXT("Reject oversized tracking block count"), FMeteorEvent::Parse(TEXT("FM_20261215_003929_0099,2026-12-15 10:23:43.748,157,-54.22,3.80,-59.01"), false, Event));
    TestFalse(TEXT("Reject missing data"), FMeteorEvent::Parse(TEXT("Meteor7,time,5,,2,-11"), false, Event));
    IFileManager::Get().Delete(*Path);
    return true;
}
#endif
