// agentbar: the menu bar item, and the owner of whichagent's global hotkeys.
//
// The badge answers "how many sessions are waiting on me" without being asked:
// finished turns with nothing left running, questions, plans and permission
// prompts. A finished turn left alone for AGENT_PARK_HOURS stops counting.
//
// Nothing here runs on a polling timer. macOS wakes this process (FSEvents)
// when Claude Code changes a session's status or a whichagent hook records an
// event; only then is `whichagent json` asked for the picture, so the badge,
// the menu, the board and the banners all come from the same code. The only
// timers are the age shown on the badge (once a minute, and only while
// something is waiting) and a single wake-up at the moment the next finished
// turn is due to be parked.
//
// Hotkeys, by physical key position so they survive Czech and British layouts:
//
//   ⌘⌃1 … ⌘⌃9   jump to the session with that number
//   ⌘⌃↩         jump to the session that asked most recently
//   ⌘⌃⌫         dismiss every banner
//   ⌘⌃W         open this menu
//
//   agentbar        run in the foreground (launchd starts it at login)

#import <Cocoa/Cocoa.h>
#import <Carbon/Carbon.h>
#import <CoreServices/CoreServices.h>

static const NSTimeInterval kAgeThreshold = 300;   // show the age past 5 minutes

static NSString *Home(NSString *rel) {
    return [NSHomeDirectory() stringByAppendingPathComponent:rel];
}

static NSString *ToolPath(void) {
    NSString *env = NSProcessInfo.processInfo.environment[@"WHICHAGENT_BIN"];
    return env.length ? env : Home(@".claude/hooks/whichagent");
}

// launchd gives login items a bare PATH, so the interpreter is named outright.
// The installer records the one it used; /usr/bin/python3 ships with the
// Command Line Tools this project already requires.
static NSString *Python(void) {
    NSString *env = NSProcessInfo.processInfo.environment[@"WHICHAGENT_PYTHON"];
    if (env.length && [NSFileManager.defaultManager isExecutableFileAtPath:env]) return env;
    return @"/usr/bin/python3";
}

static NSString *ShortAge(NSTimeInterval s) {
    if (s < 60)    return [NSString stringWithFormat:@"%.0fs", s];
    if (s < 3600)  return [NSString stringWithFormat:@"%.0fm", floor(s / 60)];
    if (s < 86400) return [NSString stringWithFormat:@"%.0fh", floor(s / 3600)];
    return [NSString stringWithFormat:@"%.0fd", floor(s / 86400)];
}

static NSString *Str(id v) { return [v isKindOfClass:NSString.class] ? v : @""; }

@interface Bar : NSObject <NSMenuDelegate>
@property (nonatomic, strong) NSStatusItem *item;
@property (nonatomic, strong) NSArray<NSDictionary *> *rows;
@property (nonatomic, strong) NSDictionary *summary;
@property (nonatomic, strong) NSTimer *ageTimer;
@property (nonatomic, strong) NSTimer *parkTimer;
@property (nonatomic) BOOL loading, dirty, hotkeysOK;
@property (nonatomic) FSEventStreamRef stream;
- (void)reload;
- (void)openMenu;
- (void)hotkey:(UInt32)hid;
@end

static Bar *gBar = nil;

// ------------------------------------------------------------------ hotkeys

enum { kHKMenu = 1, kHKLatest = 2, kHKDismiss = 3, kHKSlot = 10 };

static OSStatus HotKeyFired(EventHandlerCallRef ref, EventRef evt, void *ctx) {
    (void)ref; (void)ctx;
    EventHotKeyID hk;
    GetEventParameter(evt, kEventParamDirectObject, typeEventHotKeyID, NULL,
                      sizeof(hk), NULL, &hk);
    [gBar hotkey:hk.id];
    return noErr;
}

// Carbon rather than a Hammerspoon binding: one process owns every shortcut,
// so there is no second config to install and keep in sync, and the keycodes
// are PHYSICAL positions. Binding "1" by character on a Czech layout registers
// ⌘⌃+ instead, because the unshifted number row types + ě š č ř.
static BOOL InstallHotKeys(void) {
    static BOOL handlerInstalled = NO;
    if (!handlerInstalled) {
        EventTypeSpec spec = { kEventClassKeyboard, kEventHotKeyPressed };
        InstallApplicationEventHandler(&HotKeyFired, 1, &spec, NULL, NULL);
        handlerInstalled = YES;
    }
    static BOOL done[32];
    struct { UInt32 key, id; } keys[] = {
        { kVK_ANSI_W, kHKMenu }, { kVK_Return, kHKLatest }, { kVK_Delete, kHKDismiss },
        { kVK_ANSI_1, kHKSlot + 1 }, { kVK_ANSI_2, kHKSlot + 2 }, { kVK_ANSI_3, kHKSlot + 3 },
        { kVK_ANSI_4, kHKSlot + 4 }, { kVK_ANSI_5, kHKSlot + 5 }, { kVK_ANSI_6, kHKSlot + 6 },
        { kVK_ANSI_7, kHKSlot + 7 }, { kVK_ANSI_8, kHKSlot + 8 }, { kVK_ANSI_9, kHKSlot + 9 },
    };
    BOOL all = YES;
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); i++) {
        if (done[i]) continue;
        EventHotKeyID hid = { .signature = 'wagt', .id = keys[i].id };
        EventHotKeyRef r;
        OSStatus st = RegisterEventHotKey(keys[i].key, cmdKey | controlKey, hid,
                                          GetApplicationEventTarget(), 0, &r);
        if (st == noErr) done[i] = YES;
        else {
            all = NO;
            // Most likely the old Hammerspoon bindings still hold the key.
            fprintf(stderr, "agentbar: hotkey %u not registered (%d); "
                            "reload Hammerspoon after updating agenthud.lua\n",
                    (unsigned)keys[i].id, (int)st);
        }
    }
    return all;
}

// ------------------------------------------------------------------ fsevents

static void FSChanged(ConstFSEventStreamRef s, void *info, size_t n, void *paths,
                      const FSEventStreamEventFlags flags[], const FSEventStreamEventId ids[]) {
    (void)s; (void)info; (void)n; (void)paths; (void)flags; (void)ids;
    [gBar reload];
}

@implementation Bar

- (instancetype)init {
    if (!(self = [super init])) return nil;
    gBar = self;
    self.item = [[NSStatusBar systemStatusBar] statusItemWithLength:NSVariableStatusItemLength];
    NSMenu *menu = [[NSMenu alloc] init];
    menu.delegate = self;
    self.item.menu = menu;
    self.rows = @[];
    [self paint];

    self.hotkeysOK = InstallHotKeys();
    [self watch];
    [self reload];
    return self;
}

- (void)watch {
    NSString *state = Home(@".claude/cache/whichagent/state");
    [NSFileManager.defaultManager createDirectoryAtPath:state withIntermediateDirectories:YES
                                             attributes:nil error:nil];
    NSArray *paths = @[Home(@".claude/sessions"), state];
    FSEventStreamContext ctx = {0};
    // 0.3 s latency coalesces the burst of writes one turn edge produces into
    // a single reload.
    self.stream = FSEventStreamCreate(NULL, &FSChanged, &ctx, (__bridge CFArrayRef)paths,
                                      kFSEventStreamEventIdSinceNow, 0.3,
                                      kFSEventStreamCreateFlagNone);
    FSEventStreamSetDispatchQueue(self.stream, dispatch_get_main_queue());
    FSEventStreamStart(self.stream);
}

/** Ask whichagent for the picture, off the main thread. At most one run at a
 *  time; changes that land meanwhile cause exactly one more. */
- (void)reload {
    if (!self.hotkeysOK) self.hotkeysOK = InstallHotKeys();
    if (self.loading) { self.dirty = YES; return; }
    self.loading = YES;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        NSTask *t = [[NSTask alloc] init];
        t.executableURL = [NSURL fileURLWithPath:Python()];
        t.arguments = @[ToolPath(), @"json"];
        NSPipe *p = [NSPipe pipe];
        t.standardOutput = p;
        t.standardError = [NSFileHandle fileHandleWithNullDevice];
        NSDictionary *j = nil;
        if ([t launchAndReturnError:nil]) {
            NSData *d = [p.fileHandleForReading readDataToEndOfFile];
            [t waitUntilExit];
            id o = [NSJSONSerialization JSONObjectWithData:d options:0 error:nil];
            if ([o isKindOfClass:NSDictionary.class]) j = o;
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            self.loading = NO;
            if (j) {
                self.rows = [j[@"sessions"] isKindOfClass:NSArray.class] ? j[@"sessions"] : @[];
                self.summary = [j[@"summary"] isKindOfClass:NSDictionary.class] ? j[@"summary"] : @{};
                [self paint];
                [self schedule];
            }
            if (self.dirty) { self.dirty = NO; [self reload]; }
        });
    });
}

/** The two timers: the badge age, and the next parking deadline. */
- (void)schedule {
    NSInteger n = [self.summary[@"needs_you"] integerValue];
    if (n > 0 && !self.ageTimer) {
        self.ageTimer = [NSTimer scheduledTimerWithTimeInterval:60 repeats:YES
            block:^(NSTimer *t) { (void)t; [self paint]; }];
        self.ageTimer.tolerance = 10;
    } else if (n == 0) {
        [self.ageTimer invalidate];
        self.ageTimer = nil;
    }

    [self.parkTimer invalidate];
    self.parkTimer = nil;
    id next = self.summary[@"next_change"];
    if ([next respondsToSelector:@selector(doubleValue)]) {
        NSTimeInterval in = [next doubleValue] - NSDate.date.timeIntervalSince1970 + 1;
        if (in > 0) {
            self.parkTimer = [NSTimer scheduledTimerWithTimeInterval:in repeats:NO
                block:^(NSTimer *t) { (void)t; [self reload]; }];
            self.parkTimer.tolerance = 30;
        }
    }
}

- (void)paint {
    NSInteger n = [self.summary[@"needs_you"] integerValue];
    id since = self.summary[@"oldest_since"];
    NSTimeInterval oldest = [since respondsToSelector:@selector(doubleValue)]
        ? NSDate.date.timeIntervalSince1970 - [since doubleValue] : 0;

    NSStatusBarButton *b = self.item.button;
    // Filled and titled when something wants you; hollow and untitled when
    // nothing does. The resting state stays quiet or it stops being a signal.
    NSImage *img = [NSImage imageWithSystemSymbolName:(n > 0 ? @"hand.raised.fill" : @"hand.raised")
                             accessibilityDescription:@"sessions waiting"];
    img.template = YES;
    b.image = img;
    b.imagePosition = n > 0 ? NSImageLeft : NSImageOnly;
    b.alphaValue = n > 0 ? 1.0 : 0.55;
    if (n > 0 && oldest >= kAgeThreshold)
        b.title = [NSString stringWithFormat:@" %ld · %@", (long)n, ShortAge(oldest)];
    else if (n > 0)
        b.title = [NSString stringWithFormat:@" %ld", (long)n];
    else
        b.title = @"";
    b.toolTip = n > 0
        ? [NSString stringWithFormat:@"%ld session%@ waiting on you, longest %@",
              (long)n, n == 1 ? @"" : @"s", ShortAge(oldest)]
        : @"nothing waiting on you";
}

// --------------------------------------------------------------------- menu

static NSString *Label(NSDictionary *r) {
    NSString *state = Str(r[@"state"]), *reason = Str(r[@"reason"]);
    if ([state isEqualToString:@"needs_you"]) {
        if ([reason isEqualToString:@"question"])   return @"asks you";
        if ([reason isEqualToString:@"plan"])       return @"plan ready";
        if ([reason isEqualToString:@"permission"]) return @"needs permission";
        return @"finished";
    }
    if ([state isEqualToString:@"background"]) {
        NSUInteger k = [r[@"background"] isKindOfClass:NSArray.class] ? [r[@"background"] count] : 0;
        return [NSString stringWithFormat:@"%lu task%@ running", (unsigned long)k, k == 1 ? @"" : @"s"];
    }
    return state;
}

- (NSMenuItem *)rowItem:(NSDictionary *)r {
    NSString *name = Str(r[@"name"]);
    if (name.length > 42) name = [[name substringToIndex:41] stringByAppendingString:@"…"];
    NSString *state = Str(r[@"state"]);
    BOOL waiting = [state isEqualToString:@"needs_you"];
    NSInteger slot = [r[@"slot"] respondsToSelector:@selector(integerValue)] ? [r[@"slot"] integerValue] : 0;

    NSMutableString *title = [NSMutableString string];
    if (waiting && slot > 0) [title appendFormat:@"%ld   ", (long)slot];
    [title appendFormat:@"%@  ·  %@", name, Label(r)];
    double waited = [r[@"waited"] doubleValue];
    if (waiting || [state isEqualToString:@"parked"]) [title appendFormat:@"  %@", ShortAge(waited)];

    NSMenuItem *mi = [[NSMenuItem alloc] initWithTitle:title action:@selector(jump:)
                                         keyEquivalent:(waiting && slot > 0 && slot <= 9
                                                            ? [@(slot) stringValue] : @"")];
    mi.keyEquivalentModifierMask = 0;          // bare digits while the menu is open
    mi.target = self;
    mi.representedObject = Str(r[@"sid"]);

    // Second line: what it said or asked, and where. This is the triage: what
    // each session wants, readable before you switch to any of them.
    NSString *what = Str(r[@"detail"]).length ? Str(r[@"detail"]) : Str(r[@"said"]);
    NSString *where = Str(r[@"project"]);
    if (Str(r[@"branch"]).length) where = [where stringByAppendingFormat:@" · %@", r[@"branch"]];
    NSString *sub = what.length ? [NSString stringWithFormat:@"%@\n%@", what, where] : where;
    if (@available(macOS 14.4, *)) {
        mi.subtitle = sub;
    } else {
        mi.toolTip = sub;
    }
    if (!waiting) {
        mi.attributedTitle = [[NSAttributedString alloc] initWithString:title attributes:@{
            NSForegroundColorAttributeName: NSColor.secondaryLabelColor}];
    }
    return mi;
}

- (void)menuNeedsUpdate:(NSMenu *)menu {
    [menu removeAllItems];
    // Built from the picture already in hand: opening the menu costs nothing.
    // A fresh read is requested at the same time, for the next look.
    [self reload];

    NSMutableArray *needs = [NSMutableArray array], *busy = [NSMutableArray array],
                   *parked = [NSMutableArray array], *idle = [NSMutableArray array];
    for (NSDictionary *r in self.rows) {
        NSString *s = Str(r[@"state"]);
        if ([s isEqualToString:@"needs_you"]) [needs addObject:r];
        else if ([s isEqualToString:@"working"] || [s isEqualToString:@"background"]) [busy addObject:r];
        else if ([s isEqualToString:@"parked"]) [parked addObject:r];
        else [idle addObject:r];
    }

    void (^header)(NSString *) = ^(NSString *t) {
        if (@available(macOS 14.0, *)) {
            [menu addItem:[NSMenuItem sectionHeaderWithTitle:t]];
        } else {
            NSMenuItem *h = [[NSMenuItem alloc] initWithTitle:t action:NULL keyEquivalent:@""];
            h.enabled = NO;
            [menu addItem:h];
        }
    };

    if (needs.count) {
        header([NSString stringWithFormat:@"Waiting on you  (⌘⌃1–9 from anywhere)"]);
        for (NSDictionary *r in needs) [menu addItem:[self rowItem:r]];
    } else {
        NSMenuItem *none = [[NSMenuItem alloc] initWithTitle:@"Nothing waiting on you"
                                                      action:NULL keyEquivalent:@""];
        none.enabled = NO;
        [menu addItem:none];
    }
    if (busy.count) {
        [menu addItem:[NSMenuItem separatorItem]];
        header(@"Working");
        for (NSDictionary *r in busy) [menu addItem:[self rowItem:r]];
    }
    for (NSArray *group in @[parked, idle]) {
        if (!group.count) continue;
        NSString *t = group == parked
            ? [NSString stringWithFormat:@"Parked (%lu)", (unsigned long)group.count]
            : [NSString stringWithFormat:@"Idle (%lu)", (unsigned long)group.count];
        NSMenuItem *holder = [[NSMenuItem alloc] initWithTitle:t action:NULL keyEquivalent:@""];
        NSMenu *sub = [[NSMenu alloc] init];
        for (NSDictionary *r in group) [sub addItem:[self rowItem:r]];
        holder.submenu = sub;
        if (group == parked) [menu addItem:[NSMenuItem separatorItem]];
        [menu addItem:holder];
    }

    NSMutableArray *aside = [NSMutableArray array];
    for (NSDictionary *r in self.rows)
        if ([r[@"set_aside"] boolValue]) [aside addObject:r];
    if (aside.count) {
        [menu addItem:[NSMenuItem separatorItem]];
        NSMenuItem *tidy = [[NSMenuItem alloc]
            initWithTitle:[NSString stringWithFormat:@"Close %lu session%@ left alone…",
                           (unsigned long)aside.count, aside.count == 1 ? @"" : @"s"]
                   action:@selector(tidy:) keyEquivalent:@""];
        tidy.target = self;
        tidy.representedObject = aside;
        [menu addItem:tidy];
    }

    [menu addItem:[NSMenuItem separatorItem]];
    NSMenuItem *quit = [[NSMenuItem alloc] initWithTitle:@"Quit whichagent"
                                                  action:@selector(terminate:) keyEquivalent:@"q"];
    quit.target = NSApp;
    [menu addItem:quit];
}

- (void)openMenu {
    [self.item.button performClick:nil];
}

- (void)run:(NSArray<NSString *> *)args {
    NSTask *t = [[NSTask alloc] init];
    t.executableURL = [NSURL fileURLWithPath:Python()];
    t.arguments = [@[ToolPath()] arrayByAddingObjectsFromArray:args];
    t.standardOutput = [NSFileHandle fileHandleWithNullDevice];
    t.standardError = [NSFileHandle fileHandleWithNullDevice];
    [t launchAndReturnError:nil];
}

- (void)jump:(NSMenuItem *)sender {
    NSString *sid = Str(sender.representedObject);
    if (sid.length) [self run:@[@"focus", @"--sid", sid]];
}

/** Housekeeping, only ever on an explicit click and a confirmation. The ids
 *  confirmed are passed along, so nothing outside the list shown is closed. */
- (void)tidy:(NSMenuItem *)sender {
    NSArray *rows = sender.representedObject;
    if (![rows isKindOfClass:NSArray.class] || !rows.count) return;
    NSMutableArray *names = [NSMutableArray array], *ids = [NSMutableArray arrayWithObjects:@"tidy", @"--yes", nil];
    for (NSDictionary *r in rows) {
        NSString *name = Str(r[@"name"]), *proj = Str(r[@"project"]);
        [names addObject:[NSString stringWithFormat:@"• %@%@", name,
                          proj.length ? [NSString stringWithFormat:@"  (%@)", proj] : @""]];
        if (Str(r[@"sid"]).length) [ids addObject:Str(r[@"sid"])];
    }
    NSAlert *a = [[NSAlert alloc] init];
    a.messageText = [NSString stringWithFormat:@"Close %lu session%@ you have left alone?",
                     (unsigned long)rows.count, rows.count == 1 ? @"" : @"s"];
    a.informativeText = [NSString stringWithFormat:
        @"%@\n\nEach can be reopened later with claude --resume, or from its banner.",
        [names componentsJoinedByString:@"\n"]];
    [a addButtonWithTitle:@"Close"];
    [a addButtonWithTitle:@"Cancel"];
    [NSApp activateIgnoringOtherApps:YES];
    if ([a runModal] == NSAlertFirstButtonReturn) [self run:ids];
}

- (void)hotkey:(UInt32)hid {
    if (hid == kHKMenu)         [self openMenu];
    else if (hid == kHKLatest)  [self run:@[@"focus", @"--latest"]];
    else if (hid == kHKDismiss) [self run:@[@"dismiss-all"]];
    else if (hid > kHKSlot && hid <= kHKSlot + 9)
        [self run:@[@"focus", [@(hid - kHKSlot) stringValue]]];
}

@end

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        // Accessory: a menu bar item with no Dock tile and no menu bar of its own.
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        Bar *bar = [[Bar alloc] init];
        (void)bar;
        [NSApp run];
    }
    return 0;
}
