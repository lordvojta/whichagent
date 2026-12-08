// agenthud: on-screen banners for coding-agent events, needing no notification
// permission.
//
//   agenthud --daemon     own every banner and lay them out (started on demand)
//   agenthud --stop       fade everything out and exit the daemon
//   agenthud <title> <subtitle> <body> <image|""> <click-cmd|""> [seconds] ...
//                         legacy client, kept for the Codex/opencode/Warp hooks
//
// Messages arrive on ~/.claude/cache/whichagent/hud.fifo, one JSON object per
// line:
//
//   {"op":"show", "sid":..., "slot":2, "title":..., "subtitle":..., "body":...,
//    "event":"done|plan|input|ended", "icon":path, "seed":repo, "ring":"#hex",
//    "secs":-1|6, "click":[argv...], "test":false}
//   {"op":"dismiss", "sid":...}      that session was answered: take it down
//   {"op":"dismiss_all"}
//   {"op":"quit"}
//
// A banner belongs to a session. A second "show" for the same session replaces
// its banner in place rather than stacking another, and "dismiss" takes it down
// the moment the session is answered anywhere.
//
// Why a daemon. Each banner used to be its own process that guessed its slot by
// counting the other agenthud processes running. Four processes each guessing
// where the others are cannot lay out a shared stack, and it failed in four
// distinct ways: the slot was computed once and never revisited, so dismissing
// the top banner left a hole; a COUNT is not a free INDEX, so if slot 0 died
// while slot 1 lived the next banner also took slot 1 and landed on top of it;
// two hooks firing together both enumerated before either appeared and picked
// the same slot; and past five they all clamped onto each other.
//
// One process owning every window makes all four go away: it knows the real
// order, does a single layout pass, and animates the survivors up when one
// leaves. It also drops the process-enumeration cost that used to run on every
// single notification.
//
// The panel is deliberately non-activating so it never steals focus mid-typing,
// which also means it can never receive key events. The global shortcuts live in
// the menu bar item (agentbar), which is always running; ⌘⌃⌫ reaches us as a
// dismiss_all message or SIGUSR1.

#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <signal.h>
#include <errno.h>
#include <sys/file.h>

static const NSInteger kMaxVisible = 5;     // past this, banners wait off screen
static const CGFloat   kMargin     = 16;
static const CGFloat   kStackGap   = 8;

// Settings come from ~/.claude/agent-sound.conf, read fresh for every banner.
//
// They used to come from this process's environment, which is whatever the
// first hook to start the daemon happened to export: the conf file was sourced
// by the shell but never exported, so AGENT_HUD_WIDTH and friends silently did
// nothing. An environment variable still wins when one is actually set.
static NSDictionary<NSString *, NSString *> *ReadConf(void) {
    NSString *path = [NSHomeDirectory() stringByAppendingPathComponent:@".claude/agent-sound.conf"];
    const char *alt = getenv("AGENT_SOUND_CONF");
    if (alt && *alt) path = @(alt);
    NSString *body = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:nil];
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    for (NSString *raw in [body componentsSeparatedByString:@"\n"]) {
        NSString *line = [raw stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        if (!line.length || [line hasPrefix:@"#"]) continue;
        NSRange eq = [line rangeOfString:@"="];
        if (eq.location == NSNotFound) continue;
        NSString *k = [[line substringToIndex:eq.location]
                          stringByReplacingOccurrencesOfString:@"export " withString:@""];
        NSString *v = [line substringFromIndex:eq.location + 1];
        NSRange hash = [v rangeOfString:@" #"];
        if (hash.location != NSNotFound) v = [v substringToIndex:hash.location];
        v = [v stringByTrimmingCharactersInSet:
                 [NSCharacterSet characterSetWithCharactersInString:@" \t\"'"]];
        out[[k stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet]] = v;
    }
    return out;
}

static NSDictionary<NSString *, NSString *> *gConf = nil;

static NSString *Setting(const char *name) {
    const char *v = getenv(name);
    if (v && *v) return @(v);
    return gConf[@(name)];
}

static BOOL EnvB(const char *name, BOOL fallback) {
    NSString *v = Setting(name);
    if (!v.length) return fallback;
    return ![v isEqualToString:@"0"];
}

static CGFloat EnvF(const char *name, CGFloat fallback) {
    NSString *v = Setting(name);
    if (!v.length) return fallback;
    double d = v.doubleValue;
    return d > 0 ? (CGFloat)d : fallback;
}

// One fixed directory shared with the hooks and the menu bar. It used to be
// under TMPDIR, which differs between a hook and a launchd login item, so the
// menu bar and the banners could not find each other.
static NSString *StatePath(NSString *leaf) {
    NSString *dir = [NSHomeDirectory() stringByAppendingPathComponent:@".claude/cache/whichagent"];
    const char *alt = getenv("WHICHAGENT_RUN_DIR");
    if (alt && *alt) dir = @(alt);
    [[NSFileManager defaultManager] createDirectoryAtPath:dir
                              withIntermediateDirectories:YES attributes:nil error:nil];
    return [dir stringByAppendingPathComponent:leaf];
}

@class HudItem;

// ---------------------------------------------------------------- manager

@interface HudManager : NSObject
@property (nonatomic, strong) NSMutableArray<HudItem *> *items;    // on screen, oldest first
@property (nonatomic, strong) NSMutableArray<HudItem *> *waiting;  // over the cap, oldest first
- (void)add:(HudItem *)item;
- (void)remove:(HudItem *)item;
- (void)relayoutAnimated:(BOOL)animated;
- (void)dismissAll;
- (void)dismissSession:(NSString *)sid;
- (void)renumber;
- (void)animate:(NSWindow *)win to:(NSRect)target duration:(NSTimeInterval)d;
- (NSArray<NSValue *> *)targetFrames;
@end

static HudManager *gMgr = nil;

// ------------------------------------------------------------------ views

@interface HudView : NSView
@property (nonatomic, weak) HudItem *item;
@property (nonatomic, weak) NSView *closeButton;
@end

// Force-clicking anything in the banner otherwise pops the macOS Look Up
// dictionary panel over it. Overriding quickLookWithEvent: to do nothing is the
// documented way to opt a view out of that gesture.
@interface HudButton : NSButton
@end
@implementation HudButton
- (void)quickLookWithEvent:(NSEvent *)e { (void)e; }
@end

@interface HudItem : NSObject
@property (nonatomic, strong) NSPanel *win;
@property (nonatomic, copy)   NSString *click;          // legacy: a shell command line
@property (nonatomic, copy)   NSArray<NSString *> *clickArgv;  // exact argv, no shell
@property (nonatomic, copy)   NSString *sid;
@property (nonatomic)         NSInteger slot;           // the session's number, 0 = none
@property (nonatomic)         BOOL sticky;
@property (nonatomic)         double seconds;
@property (nonatomic, strong) NSTimer *timer;
@property (nonatomic)         BOOL closing;
// Carried but not rendered yet. Provider is ~100% Claude Code on this machine,
// so the badge space goes to the event, which actually varies. Plumbing it now
// means adding a title-row glyph later is a rendering change only.
@property (nonatomic, copy)   NSString *provider;
@property (nonatomic, weak)   NSTextField *indexLabel;
- (instancetype)initWithTitle:(NSString *)title
                     subtitle:(NSString *)subtitle
                         body:(NSString *)body
                        image:(NSString *)image
                        click:(NSString *)click
                      seconds:(double)secs
                        event:(NSString *)event
                     provider:(NSString *)provider
                     ringSeed:(NSString *)ringSeed
                 ringOverride:(NSColor *)ringOverride
                         slot:(NSInteger)slot;
- (void)dismiss;
- (void)activateClick;
- (void)setIndex:(NSInteger)n visible:(BOOL)visible;
- (void)startTimer;
@end

@implementation HudView
- (void)mouseDown:(NSEvent *)e { (void)e; [self.item activateClick]; }
- (void)resetCursorRects {
    [self addCursorRect:self.bounds cursor:[NSCursor pointingHandCursor]];
}
- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    for (NSTrackingArea *a in [self.trackingAreas copy]) [self removeTrackingArea:a];
    [self addTrackingArea:[[NSTrackingArea alloc]
        initWithRect:self.bounds
             options:(NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways)
               owner:self userInfo:nil]];
}
- (void)quickLookWithEvent:(NSEvent *)e { (void)e; }
- (void)mouseEntered:(NSEvent *)e { (void)e; self.closeButton.alphaValue = 1.0; }
- (void)mouseExited:(NSEvent *)e  { (void)e; self.closeButton.alphaValue = 0.45; }
@end

// Event badge. The project artwork answers WHICH repo; this answers WHAT
// happened, mirroring the split already used in the audio (timbre = provider,
// melody = event). Without it all three banners look identical at a glance and
// only the subtitle text distinguishes them.
static NSImage *EventSymbol(NSString *event, NSColor **tint) {
    NSString *primary, *fallback;
    if ([event isEqualToString:@"plan"]) {
        primary = @"list.bullet.clipboard.fill"; fallback = @"doc.text.fill";
        *tint = [NSColor systemBlueColor];
    } else if ([event isEqualToString:@"ended"]) {
        primary = @"arrow.counterclockwise.circle.fill"; fallback = @"xmark.circle.fill";
        *tint = [NSColor systemGrayColor];
    } else if ([event isEqualToString:@"input"]) {
        primary = @"questionmark.circle.fill"; fallback = @"exclamationmark.circle.fill";
        *tint = [NSColor systemOrangeColor];
    } else {
        primary = @"checkmark.circle.fill"; fallback = @"checkmark";
        *tint = [NSColor systemGreenColor];
    }
    NSImage *img = [NSImage imageWithSystemSymbolName:primary accessibilityDescription:nil];
    if (!img) img = [NSImage imageWithSystemSymbolName:fallback accessibilityDescription:nil];
    return img;
}

// Ring colour identifies the REPO, not the event.
//
// Two of his projects have near identical artwork: white line art on dark
// maroon, measured 8/18/18 apart in RGB at banner size. Correct icon resolution
// cannot fix that, because the artwork really is nearly the same picture. Event
// does not lose anything by giving up the ring: it is already carried by the
// badge's SHAPE (the colour-blind-safe channel) and by the badge's own tint.
// Repo previously had no visual channel at all, only the title text, and the
// eye reaches the icon first.
//
// Hues are quantised to fixed slots rather than taken raw from the hash. A raw
// hash put the closest pair of his repos 0.015 apart on the wheel, which is the
// same colour to a human. Quantising means two repos are either clearly
// different or exactly equal, never confusingly close. A second saturation
// level doubles the buckets. Collisions are possible and are no worse than the
// current state, where every repo shares one ring.
// "#rrggbb" from config, so a colour can be pinned when the hash puts two
// projects too close. Returns nil for anything unparseable.
static NSColor *ParseHexColor(NSString *hex) {
    NSString *t = [hex stringByTrimmingCharactersInSet:
                      [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if ([t hasPrefix:@"#"]) t = [t substringFromIndex:1];
    if (t.length != 6) return nil;
    unsigned int v = 0;
    if (![[NSScanner scannerWithString:t] scanHexInt:&v]) return nil;
    return [NSColor colorWithRed:((v >> 16) & 0xFF) / 255.0
                           green:((v >> 8) & 0xFF) / 255.0
                            blue:(v & 0xFF) / 255.0
                           alpha:1.0];
}

static NSColor *RepoRingColor(NSString *seed) {
    uint32_t h = 2166136261u;
    const char *p = seed.UTF8String ?: "";
    while (*p) { h ^= (unsigned char)(*p++); h *= 16777619u; }
    // 21 hues x 3 saturations, chosen by searching a real tree of 61 repos
    // against two criteria at once rather than by picking a round number.
    //
    // 16x3 looked better on the aggregate (42 of 61 repos sharing a ring rather
    // than 55) and was WORSE where it mattered: the two projects that were
    // actually being confused both landed in slot 13 and differed only in
    // saturation, two shades of magenta. Optimising the average broke the
    // specific case. 21x3 puts that pair 0.476 apart, nearly opposite on the
    // wheel, and still cuts sharing to 25 of 61.
    //
    // A hash can never GUARANTEE any given pair separates, which is why the
    // explicit override exists: the next collision is one line of config, not
    // another re-tune of these constants.
    const uint32_t slots = 21, sats = 3;
    CGFloat hue = (CGFloat)(h % slots) / (CGFloat)slots;
    const CGFloat satTable[3] = { 0.45, 0.68, 0.90 };
    CGFloat sat = satTable[(h / slots) % sats];
    return [NSColor colorWithHue:hue saturation:sat brightness:0.95 alpha:1.0];
}

static NSTextField *Label(NSString *s, CGFloat size, NSColor *c, BOOL bold) {
    NSTextField *f = [[NSTextField alloc] initWithFrame:NSZeroRect];
    f.stringValue = s ?: @"";
    f.bezeled = NO; f.drawsBackground = NO; f.editable = NO; f.selectable = NO;
    f.font = bold ? [NSFont boldSystemFontOfSize:size] : [NSFont systemFontOfSize:size];
    f.textColor = c;
    f.lineBreakMode = NSLineBreakByTruncatingTail;
    return f;
}

// ------------------------------------------------------------------- item

@implementation HudItem

- (instancetype)initWithTitle:(NSString *)title
                     subtitle:(NSString *)subtitle
                         body:(NSString *)body
                        image:(NSString *)image
                        click:(NSString *)click
                      seconds:(double)secs
                        event:(NSString *)event
                     provider:(NSString *)provider
                     ringSeed:(NSString *)ringSeed
                 ringOverride:(NSColor *)ringOverride
                         slot:(NSInteger)slot {
    if (!(self = [super init])) return nil;
    self.click = click;
    self.slot = slot;
    self.seconds = secs;
    self.sticky = secs <= 0;
    self.provider = provider.length ? provider : @"claude";

    // The keybind hint is a fourth text row and needs about 78pt, so the
    // default height grows to fit it rather than silently dropping the repo
    // path to make room. Turning hints off returns the compact size.
    const BOOL hints  = EnvB("AGENT_HUD_HINTS", YES);
    const CGFloat s   = EnvF("AGENT_HUD_SCALE", 1.0);
    const CGFloat W   = EnvF("AGENT_HUD_WIDTH", 320) * s;
    const CGFloat H   = EnvF("AGENT_HUD_HEIGHT", hints ? 80 : 68) * s;
    const CGFloat PAD = 12 * s;
    const CGFloat ICON = MAX(16.0, H - 2 * PAD);

    NSPanel *win = [[NSPanel alloc]
        initWithContentRect:NSMakeRect(0, 0, W, H)
                  styleMask:(NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    win.level = NSStatusWindowLevel;
    win.opaque = NO;
    win.backgroundColor = [NSColor clearColor];
    win.hasShadow = YES;
    win.ignoresMouseEvents = NO;
    win.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces |
                             NSWindowCollectionBehaviorFullScreenAuxiliary |
                             NSWindowCollectionBehaviorStationary;
    self.win = win;

    NSVisualEffectView *bg = [[NSVisualEffectView alloc] initWithFrame:NSMakeRect(0, 0, W, H)];
    bg.material = NSVisualEffectMaterialHUDWindow;
    bg.blendingMode = NSVisualEffectBlendingModeBehindWindow;
    bg.state = NSVisualEffectStateActive;
    bg.wantsLayer = YES;
    bg.layer.cornerRadius = 16 * s;
    bg.layer.masksToBounds = YES;
    bg.layer.borderWidth = 1;
    bg.layer.borderColor = [[NSColor whiteColor] colorWithAlphaComponent:0.12].CGColor;

    HudView *hit = [[HudView alloc] initWithFrame:NSMakeRect(0, 0, W, H)];
    hit.item = self;
    [bg addSubview:hit];

    // Above the hit view, so its clicks are not swallowed by click-to-focus.
    CGFloat cb = 15 * s;
    NSButton *close = [[HudButton alloc] initWithFrame:
        NSMakeRect(W - PAD - cb, H - PAD - cb, cb, cb)];
    close.bordered = NO;
    close.title = @"";
    // nil description, not "Dismiss": that string is what the Look Up panel
    // renders. VoiceOver still gets a label from the button itself below.
    close.image = [NSImage imageWithSystemSymbolName:@"xmark.circle.fill"
                            accessibilityDescription:nil];
    close.accessibilityLabel = @"Dismiss";
    close.imageScaling = NSImageScaleProportionallyUpOrDown;
    close.contentTintColor = [NSColor secondaryLabelColor];
    close.alphaValue = 0.45;
    close.target = self;
    close.action = @selector(dismiss);
    [bg addSubview:close positioned:NSWindowAbove relativeTo:hit];
    hit.closeButton = close;

    NSColor *tint = [NSColor systemGreenColor];
    NSImage *badgeImg = EventSymbol(event ?: @"done", &tint);

    CGFloat textX = PAD;
    if (image.length) {
        NSImage *img = [[NSImage alloc] initWithContentsOfFile:image];
        if (img) {
            // The ring is a FRAME with the artwork inset inside it, not a
            // stroke on the artwork's edge.
            //
            // A 1.5pt border on a 40pt tile is a hairline running flush against
            // busy artwork, and these are only ever read in peripheral vision,
            // where a hairline is not a signal at all. Two projects with near
            // identical favicons were still not told apart by maximally
            // distinct ring colours, because the colour had no area to live
            // in. Width scales from ICON rather than from the scale factor,
            // since height is the knob the README tells people to change.
            CGFloat ringW = MAX(2.5, ICON * 0.09);
            NSView *ring = [[NSView alloc]
                initWithFrame:NSMakeRect(PAD, (H - ICON) / 2, ICON, ICON)];
            ring.wantsLayer = YES;
            ring.layer.cornerRadius = ICON * 0.22;
            ring.layer.masksToBounds = YES;

            NSImageView *iv = [[NSImageView alloc]
                initWithFrame:NSMakeRect(ringW, ringW, ICON - 2 * ringW, ICON - 2 * ringW)];
            iv.image = img;
            iv.imageScaling = NSImageScaleProportionallyUpOrDown;
            iv.wantsLayer = YES;
            iv.layer.cornerRadius = (ICON - 2 * ringW) * 0.20;
            iv.layer.masksToBounds = YES;
            // Uniform on all four sides. A single coloured edge on a tile is a
            // banned pattern here, and a frame also survives at small sizes
            // where a glyph would not.
            NSColor *ringColor = ringOverride ?: RepoRingColor(ringSeed.length ? ringSeed : title);
            ring.layer.backgroundColor = [ringColor colorWithAlphaComponent:0.95].CGColor;
            [ring addSubview:iv];
            [hit addSubview:ring];

            // Badge, overhanging the icon corner so its size is not capped by
            // the icon. Floored at 11pt: at scale 0.5 a proportional badge
            // would be 9pt and unreadable.
            CGFloat bs = MAX(11.0, ICON * 0.42);
            NSRect ir = ring.frame;
            NSImageView *bv = [[NSImageView alloc] initWithFrame:
                NSMakeRect(NSMaxX(ir) - bs * 0.72, NSMinY(ir) - bs * 0.24, bs, bs)];
            bv.image = badgeImg;
            bv.contentTintColor = tint;
            bv.imageScaling = NSImageScaleProportionallyUpOrDown;
            bv.wantsLayer = YES;
            // Solid disc behind it, otherwise a green tick on green artwork
            // simply disappears.
            bv.layer.backgroundColor = [NSColor colorWithWhite:0.11 alpha:0.96].CGColor;
            bv.layer.cornerRadius = bs / 2;
            bv.layer.borderWidth = MAX(1.0, 1.2 * s);
            bv.layer.borderColor = [NSColor colorWithWhite:0.11 alpha:0.96].CGColor;
            [hit addSubview:bv positioned:NSWindowAbove relativeTo:ring];

            // Index numeral, top-left of the icon. Deliberately the opposite
            // corner from the event badge (bottom-right of the icon) and the
            // far side of the panel from the close button, so all three have
            // their own space at 360x64.
            CGFloat ns = MAX(13.0, ICON * 0.36);
            NSTextField *num = Label(@"", ns * 0.62, [NSColor labelColor], YES);
            num.alignment = NSTextAlignmentCenter;
            num.frame = NSMakeRect(NSMinX(ir) - ns * 0.28,
                                   NSMaxY(ir) - ns * 0.72, ns, ns);
            num.wantsLayer = YES;
            num.layer.backgroundColor = [NSColor colorWithWhite:0.11 alpha:0.96].CGColor;
            num.layer.cornerRadius = ns / 2;
            num.hidden = YES;
            [hit addSubview:num positioned:NSWindowAbove relativeTo:ring];
            self.indexLabel = num;
            textX = PAD + ICON + 10 * s;
        }
    }

    CGFloat tw = W - textX - PAD - cb - 6 * s;
    CGFloat f1 = 12 * s, f2 = 11 * s, f3 = 10 * s, f4 = 9 * s;
    CGFloat h1 = ceil(f1 * 1.42), h2 = ceil(f2 * 1.42);
    CGFloat h3 = ceil(f3 * 1.42), h4 = ceil(f4 * 1.42);
    CGFloat gap = 2 * s, vmargin = 5 * s;

    // The hint names the key that reaches THIS banner: its session's number
    // when it has one, so the hotkey is learned from the banner itself.
    NSString *custom = Setting("AGENT_HUD_HINT_TEXT");
    NSString *hintText = custom.length ? custom
        : (self.slot > 0 && self.slot <= 9
              ? [NSString stringWithFormat:@"⌘⌃%ld jump  ·  ⌘⌃⌫ dismiss all", (long)self.slot]
              : @"click to open  ·  ⌘⌃⌫ dismiss all");

    // Rows are dropped in priority order when they will not fit, never clipped.
    // The repo path outranks the keybind hint: the path is information available
    // nowhere else, the hint is something you stop needing once learned.
    BOOL showBody = body.length > 0;
    BOOL showHint = hints && hintText.length > 0;
    CGFloat need2  = h1 + h2 + gap + 2 * vmargin;
    CGFloat need3  = need2 + h3 + gap;
    CGFloat need2h = need2 + h4 + gap;
    CGFloat need3h = need3 + h4 + gap;
    if (showBody && showHint && need3h > H) showHint = NO;
    if (showBody && need3 > H) showBody = NO;
    if (showHint && (showBody ? need3h : need2h) > H) showHint = NO;

    CGFloat block = h1 + h2 + gap
                  + (showBody ? h3 + gap : 0)
                  + (showHint ? h4 + gap : 0);
    CGFloat top = (H + block) / 2;

    NSTextField *t1 = Label(title, f1, [NSColor labelColor], YES);
    NSTextField *t2 = Label(subtitle, f2, [NSColor secondaryLabelColor], NO);
    t1.frame = NSMakeRect(textX, top - h1, tw, h1);
    t2.frame = NSMakeRect(textX, top - h1 - gap - h2, tw, h2);
    [hit addSubview:t1];
    [hit addSubview:t2];

    CGFloat y = top - h1 - gap - h2;
    if (showBody) {
        NSTextField *t3 = Label(body, f3, [NSColor tertiaryLabelColor], NO);
        t3.frame = NSMakeRect(textX, y - gap - h3, tw, h3);
        [hit addSubview:t3];
        y -= gap + h3;
    }
    if (showHint) {
        NSTextField *t4 = Label(hintText, f4, [NSColor tertiaryLabelColor], NO);
        t4.alignment = NSTextAlignmentRight;
        t4.alphaValue = 0.75;
        t4.frame = NSMakeRect(textX, y - gap - h4, tw, h4);
        [hit addSubview:t4];
    }

    win.contentView = bg;
    win.alphaValue = 0;
    return self;
}

// Started when the banner actually reaches the screen, not when it is made: a
// banner that waited off screen behind five others still gets its full time.
- (void)startTimer {
    if (self.timer || self.seconds <= 0) return;
    self.timer = [NSTimer scheduledTimerWithTimeInterval:self.seconds repeats:NO
        block:^(NSTimer *t) { (void)t; [self dismiss]; }];
}

- (void)activateClick {
    NSTask *t = nil;
    if (self.clickArgv.count) {
        // An exact argv: absolute interpreter, absolute script. No login
        // shell, so no PATH or profile can change where the click goes.
        t = [[NSTask alloc] init];
        t.executableURL = [NSURL fileURLWithPath:self.clickArgv.firstObject];
        t.arguments = [self.clickArgv subarrayWithRange:NSMakeRange(1, self.clickArgv.count - 1)];
    } else if (self.click.length) {
        t = [[NSTask alloc] init];           // legacy hooks pass a command line
        t.executableURL = [NSURL fileURLWithPath:@"/bin/bash"];
        t.arguments = @[@"-c", self.click];
    }
    if (t) {
        t.standardOutput = [NSFileHandle fileHandleWithNullDevice];
        t.standardError = [NSFileHandle fileHandleWithNullDevice];
        [t launchAndReturnError:nil];
    }
    [self dismiss];
}

- (void)setIndex:(NSInteger)n visible:(BOOL)visible {
    self.indexLabel.stringValue = [NSString stringWithFormat:@"%ld", (long)n];
    self.indexLabel.hidden = !visible;
}

- (void)dismiss {
    if (self.closing) return;          // the X and the timeout can race
    self.closing = YES;
    [self.timer invalidate];
    self.timer = nil;
    [gMgr remove:self];
}
@end

// ---------------------------------------------------------------- manager

@implementation HudManager

- (instancetype)init {
    if ((self = [super init])) {
        _items = [NSMutableArray array];
        _waiting = [NSMutableArray array];
    }
    return self;
}

- (HudItem *)itemForSession:(NSString *)sid {
    if (!sid.length) return nil;
    for (HudItem *it in self.items)   if ([it.sid isEqualToString:sid]) return it;
    for (HudItem *it in self.waiting) if ([it.sid isEqualToString:sid]) return it;
    return nil;
}

- (void)add:(HudItem *)item {
    // One banner per session. A newer event for a session that already has one
    // replaces it where it stands instead of stacking a second, stale copy.
    HudItem *old = [self itemForSession:item.sid];
    if (old) {
        NSUInteger at = [self.items indexOfObject:old];
        if (at != NSNotFound) {
            [old.timer invalidate];
            old.closing = YES;
            [old.win orderOut:nil];
            self.items[at] = item;
            [self renumber];
            NSArray<NSValue *> *targets = [self targetFrames];
            if (targets.count == self.items.count) [item.win setFrame:targets[at].rectValue display:NO];
            item.win.alphaValue = 1.0;
            [item.win orderFrontRegardless];
            [item startTimer];
            return;
        }
        [self.waiting removeObject:old];
    }

    // Past the visible limit a banner waits off screen and comes up as soon as
    // one leaves. It is never thrown away: the old behaviour retired the oldest
    // banner even when it was a question nobody had answered yet.
    if (self.items.count >= kMaxVisible) {
        HudItem *transient = nil;
        for (HudItem *it in self.items) if (!it.sticky) { transient = it; break; }
        if (transient) {
            [transient dismiss];
        } else {
            [self.waiting addObject:item];
            return;
        }
    }
    [self show:item];
}

- (void)show:(HudItem *)item {
    [self.items addObject:item];
    [item startTimer];

    [self renumber];
    NSArray<NSValue *> *targets = [self targetFrames];
    if (targets.count != self.items.count) return;
    NSRect final = targets.lastObject.rectValue;

    // Existing banners slide out of the way first.
    for (NSUInteger i = 0; i + 1 < self.items.count; i++) {
        [self animate:self.items[i].win to:targets[i].rectValue duration:0.26];
    }

    // The newcomer rises from under the screen edge rather than fading in on the
    // spot. On a bottom anchored stack a fade reads as an object appearing out
    // of nowhere; sliding up from the edge reads as it arriving.
    NSRect start = final;
    start.origin.y -= (final.size.height + kStackGap);
    [item.win setFrame:start display:NO];
    item.win.alphaValue = 0;
    [item.win orderFrontRegardless];
    [NSAnimationContext runAnimationGroup:^(NSAnimationContext *c) {
        c.duration = 0.34;
        // Fast out of the gate, settling gently. A linear slide looks mechanical.
        c.timingFunction = [CAMediaTimingFunction functionWithControlPoints:
                            0.16f :1.0f :0.3f :1.0f];
        item.win.animator.alphaValue = 1.0;
        [item.win.animator setFrame:final display:YES];
    } completionHandler:nil];
}

- (void)dismissSession:(NSString *)sid {
    HudItem *it = [self itemForSession:sid];
    if (!it) return;
    if ([self.waiting containsObject:it]) { [self.waiting removeObject:it]; return; }
    [it dismiss];
}

- (void)animate:(NSWindow *)win to:(NSRect)target duration:(NSTimeInterval)d {
    if (NSEqualRects(win.frame, target)) return;
    [NSAnimationContext runAnimationGroup:^(NSAnimationContext *c) {
        c.duration = d;
        c.timingFunction = [CAMediaTimingFunction
            functionWithName:kCAMediaTimingFunctionEaseInEaseOut];
        [win.animator setFrame:target display:YES];
    } completionHandler:nil];
}

// Frames for every banner, in item order (oldest first).
//
// visibleFrame is read fresh on every pass, never cached: it accounts for the
// Dock and the menu bar, and it changes when the active display changes. He
// works across several displays, so a cached rect would strand the stack on the
// screen it was first laid out on.
- (NSArray<NSValue *> *)targetFrames {
    NSRect vis = [NSScreen mainScreen].visibleFrame;
    BOOL bottom = EnvB("AGENT_HUD_ANCHOR_BOTTOM", YES);
    NSMutableArray<NSValue *> *out = [NSMutableArray array];

    if (bottom) {
        // Newest at the bottom, older pushed upward, which is the direction a
        // bottom anchored stack is read in.
        CGFloat y = NSMinY(vis) + kMargin;
        NSMutableArray<NSValue *> *rev = [NSMutableArray array];
        for (HudItem *it in [self.items reverseObjectEnumerator]) {
            NSSize sz = it.win.frame.size;
            [rev addObject:[NSValue valueWithRect:
                NSMakeRect(NSMaxX(vis) - sz.width - kMargin, y, sz.width, sz.height)]];
            y += sz.height + kStackGap;
        }
        for (NSValue *v in [rev reverseObjectEnumerator]) [out addObject:v];
    } else {
        CGFloat y = NSMaxY(vis) - kMargin;
        for (HudItem *it in self.items) {
            NSSize sz = it.win.frame.size;
            [out addObject:[NSValue valueWithRect:
                NSMakeRect(NSMaxX(vis) - sz.width - kMargin, y - sz.height, sz.width, sz.height)]];
            y -= sz.height + kStackGap;
        }
    }
    return out;
}

- (void)remove:(HudItem *)item {
    if ([self.waiting containsObject:item]) { [self.waiting removeObject:item]; return; }
    if (![self.items containsObject:item]) return;
    [self.items removeObject:item];
    [NSAnimationContext runAnimationGroup:^(NSAnimationContext *c) {
        c.duration = 0.24;
        item.win.animator.alphaValue = 0;
    } completionHandler:^{
        [item.win orderOut:nil];
    }];
    [self renumber];
    // Survivors close the gap. Animated deliberately: these sit in peripheral
    // vision and windows teleporting reads as a glitch.
    [self relayoutAnimated:YES];
    if (self.waiting.count && self.items.count < kMaxVisible) {
        HudItem *next = self.waiting.firstObject;
        [self.waiting removeObjectAtIndex:0];
        [self show:next];
    }
}

- (void)relayoutAnimated:(BOOL)animated {
    NSArray<NSValue *> *targets = [self targetFrames];
    if (targets.count != self.items.count) return;
    for (NSUInteger i = 0; i < self.items.count; i++) {
        NSRect t = targets[i].rectValue;
        if (animated) {
            [self animate:self.items[i].win to:t duration:0.26];
        } else {
            [self.items[i].win setFrame:t display:YES];
        }
    }
}

// The numeral on a banner is its SESSION's number: the same number the menu
// bar, the board and ⌘⌃n use, kept for as long as the session waits. A legacy
// banner with no session number shows none.
- (void)renumber {
    BOOL show = EnvB("AGENT_HUD_INDEX", YES);
    for (HudItem *it in self.items) {
        [it setIndex:it.slot visible:(show && it.slot > 0)];
    }
}

- (void)dismissAll {
    [self.waiting removeAllObjects];
    for (HudItem *it in [self.items copy]) [it dismiss];
}
@end

// ------------------------------------------------------------------ daemon

static NSString *Str(id v) {
    return [v isKindOfClass:NSString.class] ? v : @"";
}

// Test banners are marked here, at the only point that draws, rather than by
// convention at each call site. Convention is exactly what failed once: demo
// banners carrying real project icons and names were taken for a real project
// notifying when nothing was running. A rule you have to remember is not a rule.
static void MarkTest(NSString **title, NSString **img) {
    NSString *asset = [NSHomeDirectory() stringByAppendingPathComponent:
                          @".claude/sounds/assets/test-icon.png"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:asset]) *img = asset;
    *title = [@"TEST  " stringByAppendingString:*title];
}

static void Show(NSDictionary *m) {
    gConf = ReadConf();
    NSString *title = Str(m[@"title"]);
    NSString *img = Str(m[@"icon"]);
    if ([m[@"test"] boolValue]) MarkTest(&title, &img);
    double secs = [m[@"secs"] respondsToSelector:@selector(doubleValue)] ? [m[@"secs"] doubleValue] : 6;
    if (secs == 0) secs = 6;
    NSString *ev = Str(m[@"event"]);
    HudItem *item = [[HudItem alloc] initWithTitle:title subtitle:Str(m[@"subtitle"])
                                              body:Str(m[@"body"]) image:img click:@""
                                           seconds:secs event:(ev.length ? ev : @"done")
                                          provider:@"claude" ringSeed:Str(m[@"seed"])
                                      ringOverride:ParseHexColor(Str(m[@"ring"]))
                                              slot:[m[@"slot"] respondsToSelector:@selector(integerValue)]
                                                       ? [m[@"slot"] integerValue] : 0];
    item.sid = Str(m[@"sid"]);
    NSMutableArray *argv = [NSMutableArray array];
    for (id a in ([m[@"click"] isKindOfClass:NSArray.class] ? m[@"click"] : @[])) {
        if ([a isKindOfClass:NSString.class]) [argv addObject:a];
    }
    item.clickArgv = argv;
    [gMgr add:item];
}

static void HandleJSON(NSString *line) {
    NSData *d = [line dataUsingEncoding:NSUTF8StringEncoding];
    id j = d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:nil] : nil;
    if (![j isKindOfClass:NSDictionary.class]) return;
    NSString *op = Str(j[@"op"]);
    if ([op isEqualToString:@"show"])             Show(j);
    else if ([op isEqualToString:@"dismiss"])     [gMgr dismissSession:Str(j[@"sid"])];
    else if ([op isEqualToString:@"dismiss_all"]) [gMgr dismissAll];
    else if ([op isEqualToString:@"quit"]) {
        [gMgr dismissAll];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.4 * NSEC_PER_SEC)),
                       dispatch_get_main_queue(), ^{ [NSApp terminate:nil]; });
    }
}

static NSString *Unescape(NSString *s) {
    return [[s stringByReplacingOccurrencesOfString:@"\\t" withString:@"\t"]
                stringByReplacingOccurrencesOfString:@"\\n" withString:@"\n"];
}

static void HandleLine(NSString *line) {
    if ([line hasPrefix:@"{"]) { HandleJSON(line); return; }
    if ([line isEqualToString:@"quit"]) { HandleJSON(@"{\"op\":\"quit\"}"); return; }

    // Legacy tab-separated form, still sent by the Codex, opencode and Warp
    // hooks: title, subtitle, body, image, click command, seconds, event,
    // provider, test flag, repo, ring colour.
    NSArray<NSString *> *f = [line componentsSeparatedByString:@"\t"];
    if (f.count < 1 || f[0].length == 0) return;
    NSString *(^at)(NSUInteger) = ^(NSUInteger i) {
        return i < f.count ? Unescape(f[i]) : @"";
    };
    gConf = ReadConf();
    double secs = f.count > 5 ? f[5].doubleValue : 4.5;
    if (secs == 0) secs = 4.5;
    NSString *ev = at(6).length ? at(6) : @"done";
    NSString *pv = at(7).length ? at(7) : @"claude";
    NSString *title = at(0), *img = at(3);
    if ([at(8) isEqualToString:@"1"]) MarkTest(&title, &img);
    HudItem *item = [[HudItem alloc] initWithTitle:title subtitle:at(1) body:at(2)
                                             image:img click:at(4) seconds:secs
                                             event:ev provider:pv ringSeed:at(9)
                                      ringOverride:ParseHexColor(at(10)) slot:0];
    [gMgr add:item];
}

static int RunDaemon(void) {
    // Exactly one daemon, enforced atomically. Several banners firing at once
    // all find no daemon and all try to start one, so a pidfile check here
    // would still race: every loser would already have run mkfifo, which
    // unlinks and recreates the FIFO and orphans the winner's reader. flock is
    // the only check that cannot interleave. Losers exit silently and their
    // clients then find the winner through the pidfile.
    int lockfd = open(StatePath(@"hud.lock").UTF8String, O_CREAT | O_RDWR, 0600);
    if (lockfd < 0) return 1;
    if (flock(lockfd, LOCK_EX | LOCK_NB) != 0) return 0;

    NSString *fifo = StatePath(@"hud.fifo");
    NSString *pidf = StatePath(@"hud.pid");

    // Reuse an existing FIFO rather than recreating it.
    //
    // Unlinking and remaking it orphans any client that already has the old
    // inode open: its write goes to a FIFO nobody is reading and the banner is
    // silently lost. That is a live race, not a theoretical one. A cold start
    // takes seconds, several clients pile up waiting during it, and the first
    // thing the new daemon did was pull the FIFO out from under them. It shows
    // up as banners that simply never appear, intermittently, which is easy to
    // misattribute to the renderer.
    //
    // Safe because the flock above guarantees we are the only daemon, so an
    // existing FIFO can only be one from a dead predecessor, and reusing it
    // keeps every already-open client connected.
    struct stat st;
    BOOL haveFifo = (stat(fifo.UTF8String, &st) == 0 && S_ISFIFO(st.st_mode));
    if (!haveFifo) {
        unlink(fifo.UTF8String);
        if (mkfifo(fifo.UTF8String, 0600) != 0) return 1;
    }
    int fd = open(fifo.UTF8String, O_RDWR);   // never EOFs, writers never block
    if (fd < 0) return 1;

    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    gMgr = [[HudManager alloc] init];

    [[NSString stringWithFormat:@"%d\n", getpid()]
        writeToFile:pidf atomically:YES encoding:NSUTF8StringEncoding error:nil];

    static NSMutableData *pending;
    pending = [NSMutableData data];
    static dispatch_source_t rd;
    rd = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, fd, 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(rd, ^{
        char buf[8192];
        ssize_t n = read(fd, buf, sizeof(buf));
        if (n <= 0) return;
        [pending appendBytes:buf length:(NSUInteger)n];
        const char *b = pending.bytes;
        NSUInteger start = 0;
        for (NSUInteger i = 0; i < pending.length; i++) {
            if (b[i] != '\n') continue;
            @autoreleasepool {
                NSString *line = [[NSString alloc] initWithBytes:b + start
                                                          length:i - start
                                                        encoding:NSUTF8StringEncoding];
                start = i + 1;
                if (line.length) HandleLine(line);
            }
        }
        if (start > 0) [pending replaceBytesInRange:NSMakeRange(0, start) withBytes:NULL length:0];
    });
    dispatch_resume(rd);

    // The Hammerspoon dismiss hotkey reaches us as SIGUSR1, deliberately not
    // SIGTERM. Trapping SIGTERM to mean "dismiss" made the daemon unkillable by
    // ordinary means: pkill stopped working and stale daemons piled up across
    // restarts. SIGTERM keeps its normal meaning; SIGUSR1 clears the banners.
    signal(SIGUSR1, SIG_IGN);
    static dispatch_source_t sig;
    sig = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGUSR1, 0,
                                 dispatch_get_main_queue());
    dispatch_source_set_event_handler(sig, ^{ [gMgr dismissAll]; });
    dispatch_resume(sig);

    [NSApp run];
    return 0;
}

// ------------------------------------------------------------------ client

static BOOL DaemonAlive(void) {
    NSString *pidf = StatePath(@"hud.pid");
    NSString *s = [NSString stringWithContentsOfFile:pidf
                                            encoding:NSUTF8StringEncoding error:nil];
    int pid = s.intValue;
    return pid > 0 && kill(pid, 0) == 0;
}

static NSString *Escape(NSString *s) {
    return [[(s ?: @"") stringByReplacingOccurrencesOfString:@"\t" withString:@"\\t"]
                        stringByReplacingOccurrencesOfString:@"\n" withString:@"\\n"];
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc >= 2 && strcmp(argv[1], "--daemon") == 0) return RunDaemon();

        // How many banners are actually on screen right now.
        //
        // For verifying banners from a script. System Events window counts
        // need Accessibility access, which is often denied, and judging
        // by screenshot byte size silently breaks the moment anything else
        // moves into the captured region. CGWindowList asks the window server
        // directly and needs no special permission.
        if (argc >= 2 && strcmp(argv[1], "--windows") == 0) {
            CFArrayRef list = CGWindowListCopyWindowInfo(
                kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
                kCGNullWindowID);
            int n = 0;
            if (list) {
                for (NSDictionary *w in (__bridge NSArray *)list) {
                    if ([w[(id)kCGWindowOwnerName] isEqualToString:@"agenthud"]) n++;
                }
                CFRelease(list);
            }
            printf("%d\n", n);
            return 0;
        }

        if (argc >= 2 && strcmp(argv[1], "--stop") == 0) {
            FILE *f = fopen(StatePath(@"hud.fifo").UTF8String, "w");
            if (f) { fputs("quit\n", f); fclose(f); }
            return 0;   // "quit" fades the banners, then the daemon exits
        }

        // Any other flag is a caller from an older version (Hammerspoon's
        // `agenthud --focus`, say). Refuse it rather than draw a banner titled
        // "--focus".
        if (argc < 2 || strncmp(argv[1], "--", 2) == 0) {
            fprintf(stderr, "usage: agenthud --daemon | --stop | --windows\n"
                            "       agenthud <title> [subtitle] [body] [image] [click] [secs] [event] [provider] [repo] [ring]\n");
            return 2;
        }

        NSMutableArray *parts = [NSMutableArray array];
        for (int i = 1; i <= 8; i++) {
            [parts addObject:Escape(i < argc ? @(argv[i]) : @"")];
        }
        // The daemon is long lived, so its own environment is stale and cannot
        // be consulted. The flag has to travel with the message.
        const char *t = getenv("AGENT_NOTIFY_TEST");
        [parts addObject:(t && *t && strcmp(t, "0") != 0) ? @"1" : @"0"];
        // argv 9, the repo path, seeds the ring colour.
        [parts addObject:Escape(argc > 9 ? @(argv[9]) : @"")];
        // argv 10, an explicit ring colour, overriding the hash.
        [parts addObject:Escape(argc > 10 ? @(argv[10]) : @"")];
        NSString *line = [[parts componentsJoinedByString:@"\t"] stringByAppendingString:@"\n"];

        // Start the owner on demand, then hand the banner over. Two banners
        // racing here is fine: both writes land on the same FIFO and the daemon
        // serialises them, which is the whole point of having one owner.
        for (int attempt = 0; attempt < 2; attempt++) {
            if (DaemonAlive()) {
                FILE *f = fopen(StatePath(@"hud.fifo").UTF8String, "w");
                if (f) {
                    fputs(line.UTF8String, f);
                    fclose(f);
                    return 0;
                }
            }
            if (attempt == 0) {
                NSTask *t = [[NSTask alloc] init];
                t.launchPath = [NSBundle mainBundle].executablePath
                               ?: @(argv[0]);
                t.arguments = @[@"--daemon"];
                @try { [t launch]; } @catch (__unused NSException *ex) { break; }
                // A cold daemon has to take the lock, make the FIFO and bring
                // up AppKit before it writes its pidfile. Two seconds was not
                // enough on a loaded machine: the client gave up, exited 0, and
                // the banner was silently dropped even though the daemon came
                // up a moment later. Six seconds, still polled every 50ms so a
                // warm start stays instant.
                for (int i = 0; i < 120 && !DaemonAlive(); i++) usleep(50000);
            }
        }
        fprintf(stderr, "agenthud: could not reach the daemon\n");
        return 1;
    }
}
