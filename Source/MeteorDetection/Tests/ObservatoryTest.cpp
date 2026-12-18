#include "../MeteorSpawner.h"

#if WITH_DEV_AUTOMATION_TESTS
#include "Components/WidgetComponent.h"
#include "Engine/Engine.h"
#include "Engine/GameViewportClient.h"
#include "EngineUtils.h"
#include "Misc/AutomationTest.h"
#include "Tests/AutomationCommon.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(FObservatoryReplayTest, "MeteorDetection.Observatory.Replay",
    EAutomationTestFlags::ClientContext | EAutomationTestFlags::EngineFilter)

bool FObservatoryReplayTest::RunTest(const FString& Parameters)
{
    UWorld* World = GEngine->GameViewport ? GEngine->GameViewport->GetWorld() : nullptr;
    if (!TestNotNull(TEXT("Game viewport"), World))
    {
        return false;
    }
    TActorIterator<AMeteorSpawner> Spawner(World);
    if (!TestTrue(TEXT("Observatory is running"), static_cast<bool>(Spawner)))
    {
        return false;
    }
    AMeteorSpawner* Monitor = *Spawner;
    TestNotNull(TEXT("Monitor material"), Monitor->TrailMaterial.Get());
    TestNotNull(TEXT("Readout"), Monitor->Panel->GetSlateWidget().Get());
    Monitor->ToggleReplay();
    TestEqual(TEXT("Geminids sample count"), Monitor->Archive.Num(), 14);
    TestEqual(TEXT("Replay index at launch"), Monitor->ReplayIndex, 0);
    ADD_LATENT_AUTOMATION_COMMAND(FWaitLatentCommand(0.18f));
    ADD_LATENT_AUTOMATION_COMMAND(FExecStringLatentCommand(TEXT("Shot")));
    ADD_LATENT_AUTOMATION_COMMAND(FWaitLatentCommand(0.5f));
    return true;
}
#endif
