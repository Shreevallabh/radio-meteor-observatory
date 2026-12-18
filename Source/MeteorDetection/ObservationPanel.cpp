#include "MeteorSpawner.h"
#include "Components/WidgetComponent.h"
#include "Styling/CoreStyle.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/SBoxPanel.h"
#include "Widgets/Text/STextBlock.h"

namespace
{
    const FLinearColor White(0.86f, 0.91f, 0.98f);
    const FLinearColor Muted(0.43f, 0.56f, 0.69f);
    const FLinearColor Cyan(0.26f, 0.78f, 0.88f);
    const FLinearColor Amber(1.0f, 0.65f, 0.24f);

    TSharedRef<STextBlock> Label(const FString& Text, int32 Size, FLinearColor Color)
    {
        return SNew(STextBlock)
            .Font(FCoreStyle::GetDefaultFontStyle("Regular", Size))
            .ColorAndOpacity(Color)
            .Text(FText::FromString(Text));
    }

    TSharedRef<SVerticalBox> Reading(const FString& Name, const FString& Value)
    {
        return SNew(SVerticalBox)
            + SVerticalBox::Slot().AutoHeight()[Label(Name, 17, Muted)]
            + SVerticalBox::Slot().AutoHeight().Padding(0, 2, 0, 0)[Label(Value, 25, White)];
    }
}

void AMeteorSpawner::UpdatePanel(const FMeteorEvent* Event, bool bTest)
{
    const bool bReplay = ReplayIndex != INDEX_NONE;
    const FString Status = bReplay ? TEXT("GEMINIDS 2026   /   107.5 MHz ARCHIVE")
        : bTest ? TEXT("TEST   /   SYNTHETIC MARKER") : TEXT("LIVE MONITOR   /   107.5 MHz FM");
    const FString Count = bReplay
        ? FString::Printf(TEXT("%d of %d   ·   3.5 s cadence"), ReplayIndex, Archive.Num())
        : FString::Printf(TEXT("New candidates   %d"), LiveCount);

    TSharedRef<SHorizontalBox> Details = SNew(SHorizontalBox);
    if (Event)
    {
        FString Time = Event->Timestamp.Mid(11, 8);
        Time += Event->bUtcTimestamp ? TEXT(" UTC") : TEXT(" local");
        Details->AddSlot().FillWidth(1.32f)[Reading(Event->Id, Time)];
        Details->AddSlot()[Reading(TEXT("Duration"), FString::Printf(TEXT("%.2f s"), Event->ReportedSeconds()))];
        Details->AddSlot()[Reading(TEXT("Peak"), FString::Printf(TEXT("%.2f dB"), Event->PeakDb))];
        Details->AddSlot()[Reading(TEXT("Noise floor"), FString::Printf(TEXT("%.2f dB"), Event->FloorDb))];
        Details->AddSlot()[Reading(TEXT("Above trigger"), FString::Printf(TEXT("+%.2f dB"), Event->MarginDb))];
    }
    else
    {
        Details->AddSlot().VAlign(VAlign_Center)[Label(TEXT("Waiting for a new event"), 24, White)];
    }

    const FString Controls = bReplay ? TEXT("R   Return to live      H   Hide")
                                     : TEXT("R   Replay Geminids      H   Hide");
    Panel->SetSlateWidget(
        SNew(SBorder)
        .BorderImage(FCoreStyle::Get().GetBrush("WhiteBrush"))
        .BorderBackgroundColor(FLinearColor(0.006f, 0.014f, 0.024f, 0.91f))
        .Padding(FMargin(28, 15))
        [
            SNew(SVerticalBox)
            + SVerticalBox::Slot().AutoHeight()
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot()[Label(Status, 18, bTest ? Amber : Cyan)]
                + SHorizontalBox::Slot().AutoWidth()[Label(Count, 17, Muted)]
            ]
            + SVerticalBox::Slot().VAlign(VAlign_Center)[Details]
            + SVerticalBox::Slot().AutoHeight()
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot()[Label(TEXT("Sky paths are illustrative"), 17, Muted)]
                + SHorizontalBox::Slot().AutoWidth()[Label(Controls, 17, Muted)]
            ]
        ]);
}
