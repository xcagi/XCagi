// Scoped test-only ScreenCaptureKit session. Samples are dropped without reading or storing them.
#import <CoreGraphics/CoreGraphics.h>
#import <CoreMedia/CoreMedia.h>
#import <Foundation/Foundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>

@interface XCPrivateCaptureSink : NSObject <SCStreamOutput>
@end
@implementation XCPrivateCaptureSink
- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sample
        ofType:(SCStreamOutputType)type {}
@end

// Entry points and state changes run on the Python test's main thread.
static SCStream *stream;
static XCPrivateCaptureSink *sink;
static int phase;

int xc_capture_state(void) { return phase; }

void xc_start_capture(pid_t fixturePID) {
    if (!CGPreflightScreenCaptureAccess()) { phase = -1; return; }
    phase = 1;
    [SCShareableContent getShareableContentExcludingDesktopWindows:YES onScreenWindowsOnly:YES
        completionHandler:^(SCShareableContent *content, NSError *error) {
            dispatch_async(dispatch_get_main_queue(), ^{
                if (phase != 1) return;
                if (error) { phase = (int)error.code; return; }
                SCDisplay *primary = nil;
                SCRunningApplication *fixture = nil;
                for (SCDisplay *display in content.displays)
                    if (display.displayID == CGMainDisplayID()) primary = display;
                for (SCRunningApplication *app in content.applications)
                    if (app.processID == fixturePID) fixture = app;
                if (!primary || !fixture) { phase = -2; return; }
                SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:primary
                    includingApplications:@[fixture] exceptingWindows:@[]];
                SCStreamConfiguration *config = [SCStreamConfiguration new];
                config.width = 16;
                config.height = 16;
                config.minimumFrameInterval = CMTimeMake(1, 1);
                config.capturesAudio = NO;
                config.queueDepth = 3;
                stream = [[SCStream alloc] initWithFilter:filter configuration:config delegate:nil];
                sink = [XCPrivateCaptureSink new];
                NSError *outputError = nil;
                if (![stream addStreamOutput:sink type:SCStreamOutputTypeScreen
                          sampleHandlerQueue:dispatch_get_global_queue(QOS_CLASS_UTILITY, 0)
                                       error:&outputError]) {
                    phase = outputError ? (int)outputError.code : -3;
                    return;
                }
                [stream startCaptureWithCompletionHandler:^(NSError *startError) {
                    dispatch_async(dispatch_get_main_queue(), ^{
                        if (phase == 1) phase = startError ? (int)startError.code : 2;
                    });
                }];
            });
        }];
}

void xc_stop_capture(void) {
    phase = 3;
    if (!stream) { phase = 0; return; }
    [stream stopCaptureWithCompletionHandler:^(NSError *error) {
        dispatch_async(dispatch_get_main_queue(), ^{
            stream = nil;
            sink = nil;
            phase = 0;
        });
    }];
}
